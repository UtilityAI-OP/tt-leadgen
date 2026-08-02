# tt-leadgen runtime image.
#
# One image, two entry points:
#   - default CMD runs the FastAPI dashboard on :8000
#   - the scheduled scanner reuses this same image with a command override
#     (python main.py --scan) from the ECS scheduled task.
#
# State (data/listings.json, alerts.json, users) lives on an EFS volume mounted
# at /app/data at runtime, NOT in the image. Secrets arrive as environment
# variables injected by the ECS task definition; settings.py reads os.environ
# (real env wins over any .env), so no .env is baked in.
FROM python:3.11-slim

# Non-root runtime user. uid/gid 1000 must match the EFS access point POSIX
# owner defined in tt-aws-cdk (leadgen_stack.py) so the mounted /app/data is
# writable by the app.
RUN groupadd --gid 1000 app \
 && useradd --uid 1000 --gid 1000 --create-home app

WORKDIR /app

# Dependencies first so code changes don't bust the pip cache layer.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Application code (see .dockerignore for what is left out).
COPY . .

# /app/data is the EFS mount point at runtime; create it and hand ownership of
# the tree to the non-root user.
RUN mkdir -p /app/data && chown -R app:app /app

USER app

EXPOSE 8000

# Local liveness probe (docker run / compose). ECS uses the task-definition
# health check + the ALB target group health check instead; both hit /health,
# the unauthenticated 200 route in dashboard.py.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status==200 else 1)"

CMD ["python", "main.py", "--dashboard"]
