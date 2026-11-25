#!/usr/bin/env bash
# Build the linux/arm64 image, push it to ECR and roll every service in the cluster.
# Usage: AWS_PROFILE=<profile> AWS_REGION=<region> scripts/build-push.sh <ecr-repository-url> <cluster-name>
# Both values are Terraform outputs of infra/: ecr_repository_url and cluster_name.
set -euo pipefail

usage() {
  echo "Usage: AWS_PROFILE=<profile> AWS_REGION=<region> $0 <ecr-repository-url> <cluster-name>" >&2
  exit 1
}

: "${AWS_PROFILE:?AWS_PROFILE must be set}" "${AWS_REGION:?AWS_REGION must be set}"
[[ $# -eq 2 && -n "$1" && -n "$2" ]] || usage

repo_url="$1"
cluster="$2"
tag="${IMAGE_TAG:-latest}"
registry="${repo_url%%/*}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

aws ecr get-login-password --profile "$AWS_PROFILE" --region "$AWS_REGION" |
  docker login --username AWS --password-stdin "$registry"

docker buildx build --platform linux/arm64 --push -t "${repo_url}:${tag}" .

services="$(aws ecs list-services --cluster "$cluster" --profile "$AWS_PROFILE" --region "$AWS_REGION" \
  --query 'serviceArns[]' --output text)"

for service in $services; do
  aws ecs update-service --cluster "$cluster" --service "$service" --force-new-deployment \
    --profile "$AWS_PROFILE" --region "$AWS_REGION" --query 'service.serviceName' --output text
done
