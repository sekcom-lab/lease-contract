FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Bangkok

WORKDIR /app

# System libraries for magic bytes, HEIF/HEIC, Thai text shaping (raqm/fribidi/harfbuzz), and timezone
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        tzdata \
        libmagic1 \
        libheif1 \
        libraqm0 \
        libfribidi0 \
        libharfbuzz0b \
    && mkdir -p /usr/share/fonts/truetype/sarabun \
    && curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/sarabun/Sarabun-Regular.ttf" \
        -o /usr/share/fonts/truetype/sarabun/Sarabun-Regular.ttf \
    && curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/sarabun/Sarabun-Bold.ttf" \
        -o /usr/share/fonts/truetype/sarabun/Sarabun-Bold.ttf \
    && test -s /usr/share/fonts/truetype/sarabun/Sarabun-Regular.ttf \
    && test -s /usr/share/fonts/truetype/sarabun/Sarabun-Bold.ttf \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Build-time verification for Pillow raqm, uharfbuzz Thai shaping, and qrcode (PromptPay QR)
RUN python -c "from PIL import features; import uharfbuzz, qrcode; assert features.check('raqm'), 'Pillow raqm support is not enabled'; qr = qrcode.make('000201'); assert qr is not None; print('Verified: raqm=True, uharfbuzz=' + str(getattr(uharfbuzz, '__version__', 'ok')) + ', qrcode=' + str(getattr(qrcode, '__version__', 'ok')))"

# Create non-root user and copy application files
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home appuser

COPY --chown=appuser:appuser app /app/app
COPY --chown=appuser:appuser sql /app/sql
COPY --chown=appuser:appuser scripts /app/scripts
COPY --chown=appuser:appuser static /app/static

USER appuser

EXPOSE 8000

CMD sh -c "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=*"
