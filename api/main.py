import os
import json
import logging
from datetime import datetime, date, timedelta
from typing import List, Optional, Dict, Any
from google.cloud import firestore, storage, secretmanager, pubsub_v1
from google.cloud import aiplatform, logging as cloud_logging
import google.auth
from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import asyncpg
import redis
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
import uvicorn

# ==================== GCP SERVICE INITIALIZATION ====================

# Initialize Cloud Logging
cloud_logging_client = cloud_logging.Client()
cloud_logging_client.setup_logging()

# Initialize Tracing
tracer_provider = TracerProvider()
cloud_trace_exporter = CloudTraceSpanExporter()
tracer_provider.add_span_processor(BatchSpanProcessor(cloud_trace_exporter))
trace.set_tracer_provider(tracer_provider)
tracer = trace.get_tracer(__name__)

# Initialize Google Cloud Clients
try:
    # Get default credentials
    credentials, project_id = google.auth.default()

    # Initialize Firestore
    db = firestore.Client(project=project_id)

    # Initialize Cloud Storage
    storage_client = storage.Client(project=project_id)

    # Initialize Secret Manager
    secret_client = secretmanager.SecretManagerServiceClient()

    # Initialize Pub/Sub
    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()

    # Initialize Vertex AI
    aiplatform.init(project=project_id, location="us-central1")

    logging.info("GCP clients initialized successfully")
except Exception as e:
    logging.error(f"Failed to initialize GCP clients: {e}")
    # In a real app, you might want to handle this more gracefully
    # For now, we'll let it raise the exception to fail fast on startup
    raise

# ==================== CONFIGURATION & SECRETS ====================

class Config:
    """GCP configuration management"""

    def __init__(self):
        self.project_id = project_id
        self.region = os.getenv("GCP_REGION", "us-central1")
        self.load_secrets()

    def load_secrets(self):
        """Load secrets from Secret Manager"""
        try:
            # Database secrets
            self.db_secrets = self.get_secret("engineerpro-db-secrets")

            # API keys
            self.gemini_api_key = self.get_secret("gemini-api-key")

            # Redis configuration
            self.redis_host = self.get_secret("redis-host")

        except Exception as e:
            logging.warning(f"Could not load secrets: {e}. Using environment variables as fallback.")
            self.db_secrets = {
                "host": os.getenv("DB_HOST", "localhost"),
                "database": os.getenv("DB_NAME", "engineerpro"),
                "user": os.getenv("DB_USER", "postgres"),
                "password": os.getenv("DB_PASSWORD", "")
            }
            self.redis_host = os.getenv("REDIS_HOST", "localhost")

    def get_secret(self, secret_id: str, version_id: str = "latest") -> Any:
        """Access secret version from Secret Manager"""
        try:
            name = f"projects/{self.project_id}/secrets/{secret_id}/versions/{version_id}"
            response = secret_client.access_secret_version(name=name)
            return json.loads(response.payload.data.decode("UTF-8"))
        except Exception as e:
            logging.error(f"Error accessing secret {secret_id}: {e}")
            raise

config = Config()

# ==================== DATABASE CONNECTIONS ====================

# Cloud SQL (PostgreSQL) connection pool
db_pool = None

async def get_db_pool():
    """Get database connection pool"""
    global db_pool
    if db_pool is None:
        db_pool = await asyncpg.create_pool(
            host=config.db_secrets.get("host"),
            database=config.db_secrets.get("database"),
            user=config.db_secrets.get("user"),
            password=config.db_secrets.get("password"),
            min_size=1,
            max_size=10,
            command_timeout=60
        )
    return db_pool

# Redis connection for caching
redis_client = redis.Redis(
    host=config.redis_host,
    port=6379,
    db=0,
    decode_responses=True
)

# ==================== FASTAPI APPLICATION ====================

app = FastAPI(
    title="EngineerPro API",
    description="GCP-optimized field service management system",
    version="2.0.0"
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://your-app.gcp.com", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Instrument FastAPI for OpenTelemetry
FastAPIInstrumentor.instrument_app(app)

# ==================== DATA MODELS ====================

class Address(BaseModel):
    street: str
    city: str
    postcode: str
    country: str = "UK"

class Engineer(BaseModel):
    id: str
    name: str
    email: str
    phone: str
    experience_level: str
    years_experience: int
    rating: float
    specialties: List[str]
    gcp_region: str = Field(default=config.region)

class Certificate(BaseModel):
    id: str
    property_address: Address
    engineer_id: str
    inspection_date: date
    expiry_date: date
    status: str
    certificate_type: str
    cost: float
    customer_rating: Optional[float] = None

class AIRequest(BaseModel):
    message: str
    context: Optional[Dict[str, Any]] = None

class AIResponse(BaseModel):
    response: str
    confidence: float
    suggested_actions: List[str]

# ==================== CACHING DECORATOR ====================

def cache_response(ttl: int = 300):
    """Decorator to cache API responses in Redis"""
    def decorator(func):
        async def wrapper(*args, **kwargs):
            # Create cache key from function name and arguments
            cache_key = f"{func.__name__}:{str(args)}:{str(kwargs)}"

            # Try to get cached result
            try:
                cached_result = redis_client.get(cache_key)
                if cached_result:
                    return json.loads(cached_result)
            except redis.exceptions.ConnectionError as e:
                logging.warning(f"Redis connection error: {e}. Bypassing cache.")

            # Execute function if not cached
            result = await func(*args, **kwargs)

            # Cache the result
            try:
                redis_client.setex(cache_key, ttl, json.dumps(result, default=str))
            except redis.exceptions.ConnectionError as e:
                logging.warning(f"Redis connection error: {e}. Could not cache result.")

            return result
        return wrapper
    return decorator

# ==================== HEALTH CHECK ENDPOINT ====================

@app.on_event("startup")
async def startup_event():
    await get_db_pool()

@app.get("/")
async def root():
    """Root endpoint with health check"""
    with tracer.start_as_current_span("health_check"):
        return {
            "message": "EngineerPro API - GCP Optimized",
            "status": "healthy",
            "project": config.project_id,
            "region": config.region,
            "timestamp": datetime.utcnow().isoformat()
        }

@app.get("/health")
async def health_check(pool: asyncpg.Pool = Depends(get_db_pool)):
    """Comprehensive health check endpoint"""
    health_status = {
        "api": "healthy",
        "database": "unknown",
        "redis": "unknown",
        "gcp_services": {}
    }

    # Check database connection
    try:
        await pool.fetchval("SELECT 1")
        health_status["database"] = "healthy"
    except Exception as e:
        health_status["database"] = f"unhealthy: {str(e)}"

    # Check Redis connection
    try:
        redis_client.ping()
        health_status["redis"] = "healthy"
    except Exception as e:
        health_status["redis"] = f"unhealthy: {str(e)}"

    # Check GCP services
    try:
        # Check Firestore
        db.collection("health").document("check").set({"timestamp": datetime.utcnow()})
        health_status["gcp_services"]["firestore"] = "healthy"
    except Exception as e:
        health_status["gcp_services"]["firestore"] = f"unhealthy: {str(e)}"

    return health_status

# ==================== CORE API ENDPOINTS ====================

@app.get("/api/engineers")
@cache_response(ttl=60)
async def get_engineers(
    specialty: Optional[str] = None,
    region: Optional[str] = None
):
    """Get engineers with optional filtering"""
    with tracer.start_as_current_span("get_engineers"):
        try:
            engineers_ref = db.collection("engineers")

            # Apply filters
            if specialty:
                engineers_ref = engineers_ref.where("specialties", "array_contains", specialty)
            if region:
                engineers_ref = engineers_ref.where("gcp_region", "==", region)

            docs = engineers_ref.stream()
            engineers = [doc.to_dict() for doc in docs]

            return {"engineers": engineers}
        except Exception as e:
            logging.error(f"Error fetching engineers: {e}")
            raise HTTPException(status_code=500, detail="Failed to fetch engineers")

@app.post("/api/engineers")
async def create_engineer(engineer: Engineer):
    """Create a new engineer"""
    with tracer.start_as_current_span("create_engineer"):
        try:
            # Store in Firestore
            doc_ref = db.collection("engineers").document(engineer.id)
            doc_ref.set(engineer.dict())

            # Publish event for async processing
            topic_path = publisher.topic_path(config.project_id, "engineer-created")
            publisher.publish(topic_path, data=json.dumps(engineer.dict(), default=str).encode("utf-8"))

            return {"message": "Engineer created successfully", "id": engineer.id}
        except Exception as e:
            logging.error(f"Error creating engineer: {e}")
            raise HTTPException(status_code=500, detail="Failed to create engineer")

@app.get("/api/certificates")
@cache_response(ttl=30)
async def get_certificates(
    status: Optional[str] = None,
    engineer_id: Optional[str] = None
):
    """Get certificates with optional filtering"""
    with tracer.start_as_current_span("get_certificates"):
        try:
            certs_ref = db.collection("certificates")

            # Apply filters
            if status:
                certs_ref = certs_ref.where("status", "==", status)
            if engineer_id:
                certs_ref = certs_ref.where("engineer_id", "==", engineer_id)

            docs = certs_ref.stream()
            certificates = [doc.to_dict() for doc in docs]

            return {"certificates": certificates}
        except Exception as e:
            logging.error(f"Error fetching certificates: {e}")
            raise HTTPException(status_code=500, detail="Failed to fetch certificates")

# ==================== AI ENDPOINTS WITH VERTEX AI ====================

@app.post("/api/ai/chat", response_model=AIResponse)
async def ai_chat(request: AIRequest, background_tasks: BackgroundTasks):
    """AI chat endpoint using Vertex AI"""
    with tracer.start_as_current_span("ai_chat"):
        try:
            # Prepare the prompt
            prompt = f"""
            You are an AI assistant for EngineerPro, a field service management system.
            Context: {request.context or 'No specific context'}
            User message: {request.message}

            Please provide a helpful, professional response focused on:
            - Certificate management
            - Engineer recommendations
            - Appointment scheduling
            - Safety compliance
            """

            # Call Vertex AI
            # Ensure the endpoint exists and is deployed.
            endpoint_name = f"projects/{config.project_id}/locations/us-central1/endpoints/gemini-pro"
            endpoint = aiplatform.Endpoint(endpoint_name)

            response = endpoint.predict(
                instances=[{"content": prompt}],
                parameters={
                    "temperature": 0.2,
                    "maxOutputTokens": 1024,
                    "topP": 0.8,
                    "topK": 40
                }
            )

            ai_text = response.predictions[0]["content"] if response.predictions else "I am sorry, I could not process your request."

            background_tasks.add_task(log_ai_interaction, request.message, ai_text)

            return AIResponse(
                response=ai_text,
                confidence=0.9,
                suggested_actions=["View Certificates", "Book Appointment", "Contact Support"]
            )

        except Exception as e:
            logging.error(f"AI chat error: {e}")
            return generate_fallback_response(request.message)

def generate_fallback_response(message: str) -> AIResponse:
    """Generate fallback responses when AI service is unavailable"""
    message_lower = message.lower()

    if any(word in message_lower for word in ['certificate', 'expir']):
        return AIResponse(
            response="I can help with certificate management. For example, I can check expiry dates. How can I assist you?",
            confidence=0.7,
            suggested_actions=["View Certificates", "Renew Certificate"]
        )

    elif any(word in message_lower for word in ['book', 'appointment']):
        return AIResponse(
            response="I can help you book an appointment. We have engineers available next week.",
            confidence=0.7,
            suggested_actions=["Check Availability", "View Engineer Profiles"]
        )

    return AIResponse(
        response="I'm here to help with certificate management, booking appointments, and finding qualified engineers.",
        confidence=0.6,
        suggested_actions=["View Dashboard", "Browse Services", "Contact Support"]
    )

async def log_ai_interaction(user_message: str, ai_response: str):
    """Log AI interactions to BigQuery for analytics"""
    try:
        from google.cloud import bigquery

        client = bigquery.Client()
        table_id = f"{config.project_id}.ai_interactions.chat_logs"

        row = {
            "timestamp": datetime.utcnow().isoformat(),
            "user_message": user_message,
            "ai_response": ai_response,
            "project_id": config.project_id,
            "region": config.region
        }

        errors = client.insert_rows_json(table_id, [row])
        if errors:
            logging.error(f"BigQuery insert errors: {errors}")

    except Exception as e:
        logging.error(f"Failed to log AI interaction: {e}")

# ==================== IMAGE PROCESSING ENDPOINT ====================

@app.post("/api/ai/analyze-image")
async def analyze_image(
    image_url: str,
    equipment_type: str = "general"
):
    """Analyze equipment images using Vertex AI Vision"""
    with tracer.start_as_current_span("analyze_image"):
        try:
            endpoint_name = f"projects/{config.project_id}/locations/us-central1/endpoints/vision-model"
            endpoint = aiplatform.Endpoint(endpoint_name)

            response = endpoint.predict(
                instances=[{
                    "content": image_url,
                    "equipment_type": equipment_type
                }],
                parameters={
                    "confidenceThreshold": 0.7,
                    "maxPredictions": 5
                }
            )

            return {
                "analysis": response.predictions[0] if response.predictions else {},
                "equipment_type": equipment_type,
                "image_url": image_url
            }

        except Exception as e:
            logging.error(f"Image analysis error: {e}")
            raise HTTPException(status_code=500, detail="Failed to analyze image")

# ==================== MAIN EXECUTION ====================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    print("Starting EngineerPro GCP-Optimized API Server")
    print(f"Project: {config.project_id}")
    print(f"Region: {config.region}")

    uvicorn.run(app, host="0.0.0.0", port=port)
