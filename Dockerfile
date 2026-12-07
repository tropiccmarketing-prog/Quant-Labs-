FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 QUANT_LAB_HOST=0.0.0.0 QUANT_LAB_DATA_DIR=/quant-data
WORKDIR /app
RUN useradd --create-home --uid 10001 quant && mkdir /quant-data && chown quant:quant /quant-data
COPY --chown=quant:quant quant_lab ./quant_lab
COPY --chown=quant:quant config ./config
COPY entrypoint.py /app/entrypoint.py
ENV QUANT_LAB_CONFIG=/app/config/paper.toml
EXPOSE 8766
ENTRYPOINT ["python", "/app/entrypoint.py"]
CMD ["python", "-m", "quant_lab", "serve"]
