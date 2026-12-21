# The copilot's web service (service/app.py) for Cloud Run. The shop and the databases are not in here.
#
#   docker build -t incident-copilot .
#
# .dockerignore lets only the files below into the build, so .env can never end up in an image.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# Libraries first: this slow layer is reused until pyproject.toml or the versions change.
COPY pyproject.toml service/constraints.txt ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" \
      > requirements.txt && pip install -r requirements.txt -c constraints.txt

COPY copilot ./copilot
COPY service ./service

# Nothing the service writes to disk matters: incidents and sessions live in Postgres.
ENV COPILOT_ACTIONS_DIR=/tmp/actions COPILOT_POSTMORTEM_DIR=/tmp/postmortems PORT=8080
RUN useradd --no-create-home copilot
USER copilot
CMD ["sh", "-c", "exec uvicorn --factory service.app:create_app --host 0.0.0.0 --port $PORT --no-access-log"]
