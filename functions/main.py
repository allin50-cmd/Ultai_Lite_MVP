import os
import json
import logging
from datetime import datetime, timedelta, date
from google.cloud import firestore, pubsub_v1
import google.auth

# Configure logging
logging.basicConfig(level=logging.INFO)

# Get project ID from credentials
try:
    credentials, project_id = google.auth.default()
except google.auth.exceptions.DefaultCredentialsError:
    # Fallback for local testing or environments where default creds are not set
    project_id = os.getenv('GCP_PROJECT')

def process_engineer_created(event, context):
    """Cloud Function to process new engineer creations."""
    try:
        data = json.loads(event['data'])
        engineer_id = data['id']

        db = firestore.Client()
        doc_ref = db.collection("engineer_search_index").document(engineer_id)
        doc_ref.set({
            "name": data["name"],
            "specialties": data["specialties"],
            "region": data.get("gcp_region", "global"),
            "rating": data["rating"],
            "created_at": datetime.utcnow()
        })

        logging.info(f"Processed engineer creation for {engineer_id}")

    except Exception as e:
        logging.error(f"Error processing engineer creation: {e}")
        raise


def process_certificate_expiry(event, context):
    """Cloud Function to check certificate expiries."""
    try:
        publisher = pubsub_v1.PublisherClient()
        db = firestore.Client()

        # Check certificates expiring in the next 30 days
        expiry_limit = datetime.utcnow() + timedelta(days=30)

        # Query Firestore. Assumes 'expiry_date' is a Timestamp.
        certs_ref = db.collection("certificates").where("expiry_date", "<=", expiry_limit).where("status", "==", "active")

        for doc in certs_ref.stream():
            certificate = doc.to_dict()
            certificate_id = doc.id

            expiry_date = certificate.get("expiry_date")

            # Ensure expiry_date is JSON serializable
            if isinstance(expiry_date, (datetime, date)):
                expiry_date_str = expiry_date.isoformat()
            else:
                expiry_date_str = str(expiry_date)

            notification_data = {
                "type": "certificate_expiry",
                "certificate_id": certificate_id,
                "expiry_date": expiry_date_str,
                "property_address": certificate.get("property_address")
            }

            # Publish notification
            if project_id:
                topic_path = publisher.topic_path(project_id, "notifications")
                publisher.publish(topic_path, data=json.dumps(notification_data).encode("utf-8"))
            else:
                logging.error("GCP_PROJECT environment variable not set. Cannot publish to Pub/Sub.")


        logging.info("Processed certificate expiry checks")

    except Exception as e:
        logging.error(f"Error processing certificate expiry: {e}")
        raise
