import os
from dotenv import load_dotenv
load_dotenv()

def settings():
    return {
        "provider": os.getenv("LLM_PROVIDER", "ollama").lower(),
        "model": os.getenv("OLLAMA_MODEL", "qwen2.5-coder:14b"),
        "ollama_host": os.getenv("OLLAMA_HOST", "http://localhost:11434"),
        "api_base": os.getenv("OPENAI_BASE_URL", ""),
        "api_key": os.getenv("OPENAI_API_KEY", ""),
        "demo": os.getenv("DEMO_MODE", "false").lower() == "true",
        "output": os.getenv("OUTPUT_DIR", "generated_projects"),
    }
