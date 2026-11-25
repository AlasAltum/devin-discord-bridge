#!/usr/bin/env bash
# Build the linux/arm64 image, push it to ECR and roll every service in the cluster.
# Usage: AWS_REGION=<region> [AWS_PROFILE=<profile>] scripts/build-push.sh <ecr-repository-url> <cluster-name>
# AWS_PROFILE is optional: without it the standard AWS credential chain applies (instance or CI role, SSO, AWS_* variables).
# Both values are Terraform outputs of infra/: ecr_repository_url and cluster_name.
set -euo pipefail

usage() {
  echo "Usage: AWS_REGION=<region> [AWS_PROFILE=<profile>] $0 <ecr-repository-url> <cluster-name>" >&2
  exit 1
}

: "${AWS_REGION:?AWS_REGION must be set}"
[[ $# -eq 2 && -n "$1" && -n "$2" ]] || usage

repo_url="$1"
cluster="$2"
tag="${IMAGE_TAG:-latest}"
registry="${repo_url%%/*}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

aws ecr get-login-password --region "$AWS_REGION" |
  docker login --username AWS --password-stdin "$registry"

docker buildx build --platform linux/arm64 --push -t "${repo_url}:${tag}" .

services="$(aws ecs list-services --cluster "$cluster" --region "$AWS_REGION" \
  --query 'serviceArns[]' --output text)"

for service in $services; do
  aws ecs update-service --cluster "$cluster" --service "$service" --force-new-deployment \
    --region "$AWS_REGION" --query 'service.serviceName' --output text
done
