FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m genie && mkdir /state && chown genie /state
COPY *.py index.html ./
COPY data ./data
ENV TWIGGY_DB=/state/twiggy.db PYTHONDONTWRITEBYTECODE=1
USER genie
EXPOSE 8000
CMD ["sh","-c","exec python -m uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
