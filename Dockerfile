FROM python:3.13-slim
WORKDIR /srv
COPY pyproject.toml app.py ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --no-create-home runner
USER runner
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
