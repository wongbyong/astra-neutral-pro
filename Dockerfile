FROM python:3.12-slim

WORKDIR /app

# Install minimal system dependencies for LightGBM (libgomp1) and CVXPY
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    libatomic1 \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV ASTRA_DATA_DIR=/app/data
ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
