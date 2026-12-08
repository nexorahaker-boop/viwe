FROM python:3.11.9-slim

WORKDIR /app

# ابزارهای سیستمی لازم برای WARP/wireproxy
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    iproute2 \
    procps \
    && rm -rf /var/lib/apt/lists/*

# نصب wireproxy (باینری رسمی، معماری amd64)
RUN curl -L -o /tmp/wireproxy.tar.gz \
    https://github.com/whyvl/wireproxy/releases/latest/download/wireproxy_linux_amd64.tar.gz \
    && tar -xzf /tmp/wireproxy.tar.gz -C /tmp \
    && mv /tmp/wireproxy /usr/local/bin/wireproxy \
    && chmod +x /usr/local/bin/wireproxy \
    && rm /tmp/wireproxy.tar.gz

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "main.py"]
