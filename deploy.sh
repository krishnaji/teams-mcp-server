#!/bin/bash

# Configuration
SERVICE_NAME="teams-mcp"
REGION="us-central1" # Change as needed

echo "🚀 Starting deployment of $SERVICE_NAME to Cloud Run..."

# Build and push the image using Google Cloud Builds
gcloud builds submit --tag gcr.io/$(gcloud config get-value project)/$SERVICE_NAME

# Deploy to Cloud Run
# Note: We are not setting env vars here to avoid exposing secrets in the script.
# You should set them in the Google Cloud Console or via gcloud secrets.
gcloud run deploy $SERVICE_NAME \
  --image gcr.io/$(gcloud config get-value project)/$SERVICE_NAME \
  --platform managed \
  --region $REGION \
  --allow-unauthenticated

echo "✅ Deployment complete!"
echo "🔗 Note: Make sure to set your environment variables (ENTRA_*, BASE_URL) in the Cloud Run console."
echo "🔗 BASE_URL should be the root URL of the deployed service (e.g. https://teams-mcp-xxx.run.app) WITHOUT /mcp suffix."
