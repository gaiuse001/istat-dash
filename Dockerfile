FROM python:3.12-alpine
WORKDIR /app
COPY server.py index.html ./
ENV PYTHONUNBUFFERED=1 PORT=8744 HOST_SYS=/host/sys
EXPOSE 8744
CMD ["python3", "/app/server.py"]
