FROM public.ecr.aws/docker/library/python:3.12-alpine

# Apply the base image's pending OS security updates at build time.
RUN apk upgrade --no-cache

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py gateway_messages.py ./
USER 10001
CMD ["python", "-u", "app.py"]
