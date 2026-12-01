# wt-e5 embedding server (CPU). Model weights are baked in so cold start does not hit the Hub.
FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir "sentence-transformers>=3.0" "peft>=0.13" fastapi "uvicorn[standard]"
COPY serving/embedding_server.py serving/embedding_server.py
RUN python -c "from serving.embedding_server import model; model()"
EXPOSE 8090
CMD ["uvicorn", "serving.embedding_server:app", "--host", "0.0.0.0", "--port", "8090"]
