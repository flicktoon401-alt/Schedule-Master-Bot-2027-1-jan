FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check

COPY appcfg.py clone.py composer.py config.py db.py forcejoin.py main.py manager.py master.py processor.py repeat.py ui.py userpost.py webapp.py ./
COPY schedule.html repeat.html mini.js ./

USER 10001:10001
CMD ["python", "main.py"]
