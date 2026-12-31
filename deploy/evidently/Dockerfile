# Compares the numbers an app receives with the numbers its model learned from. Runs without internet, only during a check.
FROM python:3.12-slim
RUN pip install --no-cache-dir evidently==0.7.23 "pandas>=2.2,<3"
ENV DO_NOT_TRACK=1 HOME=/tmp MPLCONFIGDIR=/tmp
COPY check.py /check.py
USER 65532:65532
CMD ["python", "/check.py"]
