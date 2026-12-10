FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd -m app && mkdir /data && chown app /data
USER app
EXPOSE 8000
VOLUME ["/data"]
CMD ["closeloop", "serve", "--host", "0.0.0.0", "--port", "8000", "--db", "/data/closeloop.db"]
