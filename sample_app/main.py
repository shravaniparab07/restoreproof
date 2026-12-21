from fastapi import FastAPI

app = FastAPI(title="RestoreProof Sample Orders")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "restoreproof-sample-app", "status": "running"}
