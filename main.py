import asyncio
import json
import os
import logging
from contextlib import asynccontextmanager
from typing import Optional
from datetime import datetime, timedelta

import aiohttp
from web3 import Web3

from config import get_settings

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler()]
)
logger = logging.getLogger(__name__)

class PythClient:
    BASE_URL = "https://hermes.pyth.network/v2/updates/price/latest"

    def __init__(self, session: aiohttp.ClientSession, price_id: str, onchain_decimals: int = 8):
        self.session = session
        self.price_id = price_id
        self.onchain_decimals = onchain_decimals
        self._last_price = None

    async def fetch_latest(self, retries=3) -> dict:
        params = {"ids[]": self.price_id, "parsed": "true"}
        
        for i in range(retries):
            try:
                async with self.session.get(
                    self.BASE_URL, 
                    params=params, 
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    resp.raise_for_status()
                    return await resp.json()
            except Exception as e:
                if i == retries - 1:
                    logger.error(f"Failed to fetch Pyth price after {retries} attempts")
                    raise
                await asyncio.sleep(2 ** i)

    async def get_btc_price(self) -> tuple[int, float, dict]:
        if self._last_price:
            return self._last_price
            
        data = await self.fetch_latest()
        parsed = data.get("parsed") or []
        if not parsed:
            raise RuntimeError("No parsed price data from Pyth")
            
        price_obj = parsed[0]["price"]
        price = float(price_obj["price"])
        expo = int(price_obj["expo"])
        human = price * (10 ** expo)
        onchain = int(round(human * (10 ** self.onchain_decimals)))
        
        self._last_price = (onchain, human, price_obj)
        logger.info(f"BTC price: {human:.2f}")
        return self._last_price

class PositionManagerClient:
    def __init__(self, w3: Web3, address: str, abi: list[dict], settings):
        self.w3 = w3
        self.contract = w3.eth.contract(
            address=Web3.to_checksum_address(address), 
            abi=abi
        )
        self.settings = settings
        self.position_cache = {}
        self.last_cache_clean = datetime.now()

    async def get_position_info(self, position_id: bytes) -> Optional[dict]:
        """Fetch position info with caching and retries"""
        # Clean old cache entries periodically
        if (datetime.now() - self.last_cache_clean) > timedelta(seconds=60):
            self._clean_cache()
            self.last_cache_clean = datetime.now()

        # Check cache first
        if position_id in self.position_cache:
            return self.position_cache[position_id]

        # Fetch with retries
        for attempt in range(self.settings.max_retries):
            try:
                position = self.contract.functions.positions(position_id).call()
                info = {
                    'collateral': position[3],
                    'size': position[4],
                    'is_long': position[5],
                    'owner': position[0],
                    'last_funding_time': position[6],
                    'last_fee': position[7]
                }
                # Cache the result
                self.position_cache[position_id] = info
                return info
            except Exception as e:
                if attempt == self.settings.max_retries - 1:
                    logger.error(f"Failed to fetch position {position_id.hex()} after {self.settings.max_retries} attempts: {e}")
                    return None
                await asyncio.sleep(self.settings.retry_delay * (attempt + 1))

    def _clean_cache(self):
        """Remove expired cache entries"""
        expiry = datetime.now() - timedelta(seconds=self.settings.position_cache_ttl)
        self.position_cache = {
            k: v for k, v in self.position_cache.items() 
            if v.get('_cached_at', datetime.min) > expiry
        }

    def find_liquidatable_prices_long(self, current_price: int) -> list[int]:
        return self.contract.functions.findLiquidatablePricesLong(
            int(current_price)
        ).call()

    def find_liquidatable_prices_shorts(self, current_price: int) -> list[int]:
        return self.contract.functions.findLiquidatablePricesShorts(
            int(current_price)
        ).call()

    def get_liquidation_mappings_from_price(self, price: int) -> list[bytes]:
        return self.contract.functions.getLiquidationMappingsFromPrice(
            int(price)
        ).call()

class OrderManagerClient:
    def __init__(self, w3: Web3, address: str, abi: list[dict]):
        self.w3 = w3
        self.contract = w3.eth.contract(
            address=Web3.to_checksum_address(address), 
            abi=abi
        )

    def get_orders_around_price(self, price: int) -> list[int]:
        return self.contract.functions.getNLimitOrdersAroundPrice(
            int(price)
        ).call()

class ProfitCalculator:
    def __init__(self, w3: Web3, pyth_address: str, settings):
        self.w3 = w3
        self.pyth_contract = w3.eth.contract(
            address=Web3.to_checksum_address(pyth_address),
            abi=[{
                "inputs": [{"name":"updateData","type":"bytes[]"}],
                "name":"getUpdateFee",
                "outputs": [{"name":"fee","type":"uint256"}],
                "stateMutability":"view",
                "type":"function"
            }]
        )
        self.settings = settings
        self.avax_price = 25.0
        self.consecutive_failures = 0

    async def _get_gas_estimate(self, positions_count: int = 1) -> int:
        """Calculate total gas estimate based on configured limits"""
        return (
            self.settings.gas_limits['base'] +
            (self.settings.gas_limits['per_position'] * positions_count) +
            self.settings.gas_limits['pyth_update'] +
            self.settings.gas_limits['execution']
        )

    async def estimate_profit(
        self, 
        collateral_wei: int,
        collateral_decimals: int = 18,
        positions_count: int = 1
    ) -> dict:
        """
        Returns detailed profit analysis
        
        Returns:
            dict: {
                'profit': float,           # Estimated profit in USD
                'bounty': float,           # 5% of collateral in USD
                'costs': {
                    'pyth_fee': float,     # Pyth update fee in USD
                    'gas_fee': float,      # Gas cost in USD
                    'total': float         # Total costs in USD
                },
                'breakdown': {
                    'gas_price': float,    # Current gas price in gwei
                    'gas_used': int,       # Estimated gas units
                    'avax_price': float,   # Current AVAX price
                    'collateral_usd': float # Collateral value in USD
                }
            }
        """
        try:
            # Get current gas price
            gas_price = await self.w3.eth.gas_price
            gas_price_gwei = gas_price / 1e9
            
            # Calculate gas used
            gas_used = await self._get_gas_estimate(positions_count)
            
            # Calculate costs
            gas_cost_avax = gas_used * gas_price / 1e18
            pyth_fee_avax = self.pyth_contract.functions.getUpdateFee([]).call() / 1e18
            
            # Convert to USD
            gas_cost_usd = gas_cost_avax * self.avax_price
            pyth_fee_usd = pyth_fee_avax * self.avax_price
            
            # Calculate collateral value
            collateral_usd = (collateral_wei / (10 ** collateral_decimals)) * self.avax_price
            
            # Calculate bounty (5% of collateral)
            bounty = collateral_usd * 0.05
            
            # Calculate total costs and profit
            total_cost = pyth_fee_usd + gas_cost_usd
            profit = bounty - total_cost
            
            return {
                'profit': max(0, profit),
                'bounty': bounty,
                'costs': {
                    'pyth_fee': pyth_fee_usd,
                    'gas_fee': gas_cost_usd,
                    'total': total_cost
                },
                'breakdown': {
                    'gas_price': gas_price_gwei,
                    'gas_used': gas_used,
                    'avax_price': self.avax_price,
                    'collateral_usd': collateral_usd
                }
            }
            
        except Exception as e:
            logger.error(f"Profit calculation failed: {e}")
            return {
                'profit': 0,
                'bounty': 0,
                'costs': {'pyth_fee': 0, 'gas_fee': 0, 'total': 0},
                'breakdown': {}
            }

    async def update_avax_price(self, price: float):
        """Update AVAX price for accurate cost calculations"""
        self.avax_price = price

class LiquidationMonitor:
    def __init__(self, pm: PositionManagerClient, om: Optional[OrderManagerClient], 
                 pyth: PythClient, profit_calc: ProfitCalculator, settings):
        self.pm = pm
        self.om = om
        self.pyth = pyth
        self.profit_calc = profit_calc
        self.settings = settings
        self.consecutive_failures = 0

    async def check_liquidations(self):
        try:
            # Circuit breaker check
            if self.consecutive_failures >= self.settings.circuit_breaker_threshold:
                logger.error("Circuit breaker triggered - too many consecutive failures")
                return

            # Clear cache and get latest price
            self.pyth._last_price = None
            onchain_price, human_price, _ = await self.pyth.get_btc_price()
            
            # Update AVAX price for cost calculations
            await self.profit_calc.update_avax_price(human_price)

            # Get liquidatable positions
            long_prices = self.pm.find_liquidatable_prices_long(onchain_price)
            short_prices = self.pm.find_liquidatable_prices_shorts(onchain_price)
            logger.info(f"Found {len(long_prices)} long and {len(short_prices)} short liquidation prices")

            # Process positions with profit analysis
            all_prices = long_prices + short_prices
            profitable_count = 0
            
            for price in all_prices:
                try:
                    position_ids = self.pm.get_liquidation_mappings_from_price(price)
                    if position_ids:
                        # Get position details
                        position_info = await self.pm.get_position_info(position_ids[0])
                        if not position_info:
                            continue
                            
                        # Calculate profit with detailed breakdown
                        profit_analysis = await self.profit_calc.estimate_profit(
                            collateral_wei=position_info['collateral'],
                            collateral_decimals=18,  # Adjust based on token
                            positions_count=len(position_ids)
                        )
                        
                        # Log detailed breakdown
                        breakdown = profit_analysis['breakdown']
                        costs = profit_analysis['costs']
                        
                        log_msg = (
                            f"Position at {price} | "
                            f"Collateral: ${breakdown['collateral_usd']:.2f} | "
                            f"Bounty: ${profit_analysis['bounty']:.2f} | "
                            f"Costs: ${costs['total']:.4f} "
                            f"(Gas: ${costs['gas_fee']:.4f}, Pyth: ${costs['pyth_fee']:.4f}) | "
                            f"Gas: {breakdown['gas_used']:,} @ {breakdown['gas_price']:.1f} gwei"
                        )
                        
                        if profit_analysis['profit'] >= self.settings.min_profit_threshold:
                            profitable_count += 1
                            logger.warning(f"💰 PROFITABLE: {log_msg}")
                        else:
                            logger.info(f"⏩ Unprofitable: {log_msg}")
                            
                except Exception as e:
                    logger.warning(f"Error processing price {price}: {e}")
            
            logger.info(f"Found {profitable_count} profitable liquidations this cycle")
            
            self.consecutive_failures = 0  # Reset on success
            
        except Exception as e:
            self.consecutive_failures += 1
            logger.error(f"Check failed (attempt {self.consecutive_failures}/{self.settings.circuit_breaker_threshold}): {e}")
            raise

    async def monitor(self, interval: float = 10.0):
        logger.info("Starting monitoring")
        while True:
            try:
                await self.check_liquidations()
            except Exception as e:
                logger.error(f"Monitoring error: {e}")
                await asyncio.sleep(min(60, interval * 2))
            else:
                await asyncio.sleep(interval)

@asynccontextmanager
async def aiohttp_session():
    async with aiohttp.ClientSession(
        headers={"User-Agent": "liquidation-bot/1.0"},
        timeout=aiohttp.ClientTimeout(total=15)
    ) as session:
        yield session

async def build_clients():
    try:
        settings = get_settings()
        
        w3 = Web3(Web3.HTTPProvider(settings.rpc_url, request_kwargs={"timeout": 15}))
        if not w3.is_connected():
            raise ConnectionError("Failed to connect to RPC")
        logger.info(f"Connected to chain: {w3.is_connected()}")

        # Load contract ABIs
        with open(os.path.join(os.path.dirname(__file__), "contracts", "PositionManager.json")) as f:
            pm_abi = json.load(f)
        pm = PositionManagerClient(w3, settings.position_manager_addr, pm_abi, settings)

        om = None
        if settings.order_manager_addr:
            with open(os.path.join(os.path.dirname(__file__), "contracts", "OrderManager.json")) as f:
                om_abi = json.load(f)
            om = OrderManagerClient(w3, settings.order_manager_addr, om_abi)

        # Create clients
        session_cm = aiohttp_session()
        session = await session_cm.__aenter__()
        pyth = PythClient(session, settings.btc_pricefeed_id, settings.onchain_decimals)
        
        # Add profit calculator
        profit_calc = ProfitCalculator(w3, settings.pyth_addr, settings)

        return w3, pm, om, pyth, profit_calc, settings, session_cm
    except Exception as e:
        logger.critical(f"Initialization failed: {e}")
        raise

async def main():
    try:
        w3, pm, om, pyth, profit_calc, settings, session_cm = await build_clients()
        monitor = LiquidationMonitor(pm, om, pyth, profit_calc, settings)
        await monitor.monitor(interval=settings.poll_interval)
    except KeyboardInterrupt:
        logger.info("Shutdown requested")
    except Exception as e:
        logger.critical(f"Fatal error: {e}")
    finally:
        if 'session_cm' in locals():
            await session_cm.__aexit__(None, None, None)
        logger.info("Shutdown complete")

if __name__ == "__main__":
    asyncio.run(main())