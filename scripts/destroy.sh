#!/usr/bin/env bash
# Deletes the CloudFormation stack. The S3 exports bucket is retained on purpose
# (exported chat files are kept "for future use"); empty and delete it manually if needed.
set -euo pipefail
STACK_NAME="${STACK_NAME:-academic-chat}"
export AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}"
aws cloudformation delete-stack --stack-name "$STACK_NAME"
aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME"
echo "Stack $STACK_NAME deleted."
