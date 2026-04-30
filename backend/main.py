import os
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource, SERVICE_NAME
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor


http_requests_total = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "route", "status"],
)

http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "route"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5],
)

support_tickets_created_total = Counter(
    "support_tickets_created_total",
    "Total support tickets created",
)

support_responses_sent_total = Counter(
    "support_responses_sent_total",
    "Total support tickets resolved",
)


def init_tracing():
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not endpoint:
        return
    service_name = os.getenv("OTEL_SERVICE_NAME", "support-backend")
    resource = Resource.create({SERVICE_NAME: service_name})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=endpoint + "/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)


init_tracing()

app = FastAPI(title="Support Backend")
FastAPIInstrumentor.instrument_app(app)


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)
    start = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - start
    route_obj = request.scope.get("route")
    route = route_obj.path if route_obj else request.url.path
    http_requests_total.labels(request.method, route, str(response.status_code)).inc()
    http_request_duration_seconds.labels(request.method, route).observe(elapsed)
    return response


tickets: list[dict] = []


class TicketIn(BaseModel):
    text: str


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/tickets", status_code=201)
def create_ticket(body: TicketIn):
    ticket = {"id": str(uuid.uuid4()), "text": body.text, "resolved": False}
    tickets.append(ticket)
    support_tickets_created_total.inc()
    return ticket


@app.get("/api/tickets")
def list_tickets():
    return tickets


@app.patch("/api/tickets/{ticket_id}/resolve")
def resolve_ticket(ticket_id: str):
    for ticket in tickets:
        if ticket["id"] == ticket_id:
            ticket["resolved"] = True
            support_responses_sent_total.inc()
            return ticket
    raise HTTPException(status_code=404, detail="Ticket not found")


@app.get("/api/stats")
def get_stats():
    total = len(tickets)
    resolved = sum(1 for t in tickets if t["resolved"])
    return {
        "total_tickets": total,
        "resolved_tickets": resolved,
        "open_tickets": total - resolved,
    }
