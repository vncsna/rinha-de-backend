FROM python:3.12-slim AS build
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY data ./data
COPY prepare.py .
RUN python prepare.py

FROM python:3.12-slim
WORKDIR /app
ENV UVICORN_LOOP=uvloop
COPY --from=build /usr/local /usr/local
COPY --from=build /app/data/vectors.npy /app/data/labels.npy ./data/
COPY data/mcc_risk.json data/normalization.json ./data/
COPY app ./app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
