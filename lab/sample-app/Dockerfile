FROM python:3.12-slim

WORKDIR /app
RUN addgroup --system app && adduser --system --ingroup app app

RUN pip install --no-cache-dir fastapi uvicorn
COPY app.py .

USER app
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
