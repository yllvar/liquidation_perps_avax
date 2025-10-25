from pydantic_settings import BaseSettings
from pydantic import Field, ValidationError
from typing import Optional
import os

class Settings(BaseSettings):
    # Required settings
    rpc_url: str = Field(..., env='RPC_URL')
    position_manager_addr: str = Field(..., env='POSITION_MANAGER_ADDR')
    btc_pricefeed_id: str = Field(..., env='BTC_PRICEFEED_ID')
    pyth_addr: str = Field(..., env='PYTH_ADDR')  # Updated to match .env
    
    # Optional settings
    private_key: Optional[str] = Field(None, env='PRIVATE_KEY')
    order_manager_addr: Optional[str] = Field(None, env='ORDER_MANAGER_ADDR')
    
    # Performance settings
    onchain_decimals: int = 8
    poll_interval: float = 10.0
    min_profit_threshold: float = 1.0
    max_retries: int = 3
    retry_delay: float = 1.0
    circuit_breaker_threshold: int = 5
    position_cache_ttl: float = 60.0
    
    # Gas limits
    gas_limits: dict = {
        'base': 21000,
        'per_position': 45000,
        'pyth_update': 200000,
        'execution': 150000
    }

    # Debug method
    def __init__(self, **data):
        print(f"[DEBUG] Raw input data: {data}")
        print(f"[DEBUG] ENV PYTH_ADDRESS: {os.getenv('PYTH_ADDRESS')}")
        try:
            super().__init__(**data)
        except ValidationError as e:
            print(f"[DEBUG] Validation error details: {e.errors()}")
            raise

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"

def get_settings() -> Settings:
    print(f"[DEBUG] Current working directory: {os.getcwd()}")
    print(f"[DEBUG] .env exists: {os.path.exists('.env')}")
    return Settings()