FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ app/
COPY scenarios/ scenarios/
COPY history/ history/
COPY docs/ docs/
COPY planner/ planner/
COPY baseline_client.py .
ENV PORT=8090
EXPOSE 8090 8100
CMD ["python", "app/server.py"]
