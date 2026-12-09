FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY experiments.py .
COPY zip_game.py .
COPY options_puzzle.py .
COPY bank_ceo.py .
COPY cb_governor.py .
COPY binomial_puzzle.py .
COPY static/ static/

RUN mkdir -p data

EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
