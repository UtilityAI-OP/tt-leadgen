import json
import os
from typing import List, Dict
from brightdata_client import BrightDataClient
from paths import DATA_DIR

USE_MOCK = os.getenv('USE_MOCK_LISTINGS', 'false').lower() in ('1', 'true', 'yes')

class ListingProvider:
    def __init__(self):
        self.use_mock = USE_MOCK
        self._client = None
        if not self.use_mock:
            self._client = BrightDataClient()

    def fetch_listings(self, keyword: str = "tractor", limit: int = 10, extra_input: dict = None, stop_check=None) -> List[Dict]:
        if self.use_mock:
            return self._fetch_mock(limit)
        else:
            return self._client.fetch_listings(keyword, limit, extra_input=extra_input, stop_check=stop_check)

    def _fetch_mock(self, limit: int) -> List[Dict]:
        """Return mock data for testing."""
        mock_file = os.path.join(DATA_DIR, "mock_listings.json")
        if os.path.exists(mock_file):
            with open(mock_file, "r") as f:
                data = json.load(f)
                return data[:limit]
        # Fallback hardcoded
        return [
            {
                "id": "123456789",
                "title": "John Deere 4450 Tractor",
                "price": "$18,500",
                "location": "Grand Island, NE",
                "description": "1985 John Deere 4450, 4200 hours, runs great.",
                "url": "https://facebook.com/marketplace/item/123456789",
                "image_url": "https://example.com/tractor.jpg",
                "posted_time": "2026-07-20T14:30:00"
            }
        ]