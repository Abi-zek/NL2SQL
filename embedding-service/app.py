from fastapi import FastAPI
from pydantic import BaseModel
from sentence_transformers import SentenceTransformer

MODEL_NAME = "intfloat/e5-small-v2"
app = FastAPI(title="NL2SQL Embedding Service", version="0.1.0")
model = SentenceTransformer(MODEL_NAME)


class EmbedRequest(BaseModel):
    text: str


class EmbedResponse(BaseModel):
    model: str
    dimension: int
    embedding: list[float]


@app.get("/health")
def health():
    return {"status": "UP", "model": MODEL_NAME, "dimension": 384}


@app.post("/embed/passage", response_model=EmbedResponse)
def embed_passage(req: EmbedRequest):
    vec = model.encode(f"passage: {req.text}", normalize_embeddings=True).tolist()
    return EmbedResponse(model=MODEL_NAME, dimension=len(vec), embedding=vec)


@app.post("/embed/query", response_model=EmbedResponse)
def embed_query(req: EmbedRequest):
    vec = model.encode(f"query: {req.text}", normalize_embeddings=True).tolist()
    return EmbedResponse(model=MODEL_NAME, dimension=len(vec), embedding=vec)
