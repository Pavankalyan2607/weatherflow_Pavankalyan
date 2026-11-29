FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# 1) dependencies first, so this layer is cached until requirements.txt changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2) then the package (editable, so paths built from the code folder match /app)
COPY pyproject.toml config.yaml ./
COPY src ./src
COPY sql ./sql
RUN pip install --no-cache-dir -e .

# 3) run as a non-root user
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown -R app:app /app
USER app

ENTRYPOINT ["python", "-m", "weatherflow"]
CMD ["run"]
