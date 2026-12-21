from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.demo import run_demo

app = FastAPI(title="RestoreProof API", version="0.1.0")


class DemoRequest(BaseModel):
    fault: str = "missing_uploads"


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/demo/run")
def demo(request: DemoRequest) -> dict:
    if request.fault not in {"missing_uploads", "missing_record", "missing_secret"}:
        raise HTTPException(400, "Unsupported demo fault")
    return run_demo(request.fault)
