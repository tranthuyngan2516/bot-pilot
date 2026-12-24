FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --disable-pip-version-check -r requirements.txt

RUN groupadd --gid 1000 botpilot \
    && useradd --uid 1000 --gid botpilot --create-home botpilot \
    && install -d -o botpilot -g botpilot /app/reports /app/data/articles

COPY main.py ./
COPY src/ ./src/
COPY prompts/system_prompt.txt ./prompts/

USER botpilot
ENTRYPOINT ["python", "main.py"]
