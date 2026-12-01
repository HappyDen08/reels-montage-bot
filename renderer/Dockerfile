FROM python:3.12.16-alpine3.23

# Alpine's ffmpeg has every filter the renderer uses without Debian's GPU libraries (LLVM, Mesa)
RUN apk add --no-cache ffmpeg \
    && adduser -D -u 1000 app

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
