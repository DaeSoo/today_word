FROM python:3.12-slim
WORKDIR /app
COPY server.py index.html seed.json ./
RUN useradd -u 10001 app && mkdir /data && chown app /data
USER app
ENV DB_PATH=/data/words.db PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "server.py"]
