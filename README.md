# Liquidation Bot for Avalanche Perpetuals

A monitoring bot that identifies and evaluates profitable liquidation opportunities on Avalanche-based perpetual contracts.

## Features

- Real-time monitoring of liquidatable positions
- Profitability analysis (5% liquidation bounty)
- Pyth oracle integration for accurate price feeds
- Configurable thresholds and parameters
- Circuit breaker for error handling

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Configure environment variables:
```bash
cp .env.example .env
nano .env
```

3. Run the bot:
```bash
python main.py
```

## Configuration

Edit `.env` to configure:
- RPC endpoint
- Contract addresses
- Profit thresholds
- Monitoring intervals

## Requirements

- Python 3.11+
- Web3.py
- Pydantic
- aiohttp

## Logging

Logs are stored in:
- Console output (INFO level)
- `liquidation_bot.log` (DEBUG level)