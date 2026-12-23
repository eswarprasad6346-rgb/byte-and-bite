#!/usr/bin/env bash
set -euo pipefail

# Creates all 7 Amazon DynamoDB tables and 1 Amazon SNS topic for byte&bite.
# Prerequisites: AWS CLI authenticated with admin/deploy permissions (never hardcode keys).

REGION="${AWS_REGION:-ap-south-1}"
SNS_TOPIC_NAME="${SNS_TOPIC_NAME:-bytebite-order-events}"

echo "Provisioning byte&bite AWS resources in region: ${REGION}"

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_users \
  --attribute-definitions AttributeName=user_id,AttributeType=S AttributeName=email,AttributeType=S \
  --key-schema AttributeName=user_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"email-index","KeySchema":[{"AttributeName":"email","KeyType":"HASH"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_restaurants \
  --attribute-definitions AttributeName=restaurant_id,AttributeType=S \
  --key-schema AttributeName=restaurant_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_menu_items \
  --attribute-definitions AttributeName=restaurant_id,AttributeType=S AttributeName=item_id,AttributeType=S \
  --key-schema AttributeName=restaurant_id,KeyType=HASH AttributeName=item_id,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_orders \
  --attribute-definitions AttributeName=order_id,AttributeType=S AttributeName=user_id,AttributeType=S AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=order_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"user_id-index","KeySchema":[{"AttributeName":"user_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_reviews \
  --attribute-definitions AttributeName=restaurant_id,AttributeType=S AttributeName=review_id,AttributeType=S \
  --key-schema AttributeName=restaurant_id,KeyType=HASH AttributeName=review_id,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_notifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST || true

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name bytebite_carts \
  --attribute-definitions AttributeName=cart_id,AttributeType=S \
  --key-schema AttributeName=cart_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST || true

TOPIC_ARN=$(aws sns create-topic --region "${REGION}" --name "${SNS_TOPIC_NAME}" --query 'TopicArn' --output text)
echo "SNS Topic ready: ${TOPIC_ARN}"
echo "Done. Set SNS_TOPIC_ARN=${TOPIC_ARN} and APP_MODE=aws in your EC2 .env file."
