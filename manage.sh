#!/bin/bash
set -e

# Simple script to manage the Coroot alert bridge Docker container
# Usage: ./manage.sh [start|stop|restart|logs|status|build]

ACTION="${1:-start}"

case "$ACTION" in
  start)
    echo "Starting coroot-alert-bridge..."
    docker-compose up -d
    sleep 2
    echo "Waiting for service to be ready..."
    for i in {1..30}; do
      if curl -s http://localhost:8080/healthz > /dev/null 2>&1; then
        echo "✓ Service is ready!"
        curl -s http://localhost:8080/healthz | jq .
        exit 0
      fi
      echo -n "."
      sleep 1
    done
    echo "✗ Service failed to start. Check logs with: docker-compose logs"
    exit 1
    ;;
  stop)
    echo "Stopping coroot-alert-bridge..."
    docker-compose down
    echo "Stopped."
    ;;
  restart)
    echo "Restarting coroot-alert-bridge..."
    docker-compose restart
    sleep 2
    curl -s http://localhost:8080/healthz | jq .
    ;;
  logs)
    docker-compose logs -f coroot-alert-bridge
    ;;
  status)
    if curl -s http://localhost:8080/healthz > /dev/null 2>&1; then
      echo "✓ Service is running"
      curl -s http://localhost:8080/healthz | jq .
    else
      echo "✗ Service is not running"
      exit 1
    fi
    ;;
  build)
    echo "Building Docker image..."
    docker-compose build --no-cache
    ;;
  *)
    echo "Usage: $0 [start|stop|restart|logs|status|build]"
    exit 1
    ;;
esac
