"""Source modules. Each exposes:

    NAME: str
    async def fetch(ticker: str, client: httpx.AsyncClient) -> list[NewsItem]
    def configured() -> bool        # optional; default True

A source MUST NOT raise on upstream failure — return [] and let the
aggregator log. Graceful degradation is a first principle here (as in tckr).
"""
