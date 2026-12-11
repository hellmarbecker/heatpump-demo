# Lambda container image for hpgen (numpy + pyarrow are too large for a zip package).
# Built by deploy.sh with the generator/ folder as context and requirements.txt from uv.lock.
FROM public.ecr.aws/lambda/python:3.12-arm64

COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt --target ${LAMBDA_TASK_ROOT}

COPY hpgen ${LAMBDA_TASK_ROOT}/hpgen

CMD ["hpgen.aws_lambda.handler"]
