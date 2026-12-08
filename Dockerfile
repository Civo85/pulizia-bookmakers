FROM python:3.12-slim

# Fuso orario italiano per gli orari dell'analisi
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*
ENV TZ=Europe/Rome \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY pulizia.py analisi.py interfaccia.py servizio.py modifica_config.py ./

# config.toml (con le password) NON è nell'immagine: si monta in /dati
VOLUME ["/dati"]
EXPOSE 8765
CMD ["python", "servizio.py", "-c", "/dati/config.toml"]
