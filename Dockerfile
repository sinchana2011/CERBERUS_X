FROM python:3.11-slim

# Install Tesseract OCR and PDF utilities
RUN apt-get update && apt-get install -y \
    tesseract-ocr \
    tesseract-ocr-eng \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

# Copy project files
COPY . .

# Configure Tesseract
ENV TESSERACT_CMD=/usr/bin/tesseract

# Start FastAPI
CMD sh -c "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"