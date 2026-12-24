# Same application image and existing OCR/PDF dependencies as the trial.
FROM aiops-p1-candidate:38b5b78
USER 0:0
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-chi-sim
RUN PIP_NO_INDEX=0 python -m pip install --no-cache-dir --only-binary=:all: Pillow==13.0.0 pypdfium2==5.15.2
ENTRYPOINT ["python"]
