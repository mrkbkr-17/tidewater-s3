"""S3 storage list prices, in one place with their date (the Overview's cost estimate and savings tips).

Dollars per GB-month for the first price tier, per region and S3 storage type (CloudWatch's StorageType
dimension). Read from the AWS Price List (offer AmazonS3, publication 2026-12-14) on 2026-12-16; check them
against https://aws.amazon.com/s3/pricing/ when AS_OF is more than a few months old. The estimate is storage
only: requests, transfer, retrieval and minimum storage periods are not in it, and large buckets pay a little
less per GB above 50 TB. A region not listed here uses DEFAULT_REGION's prices and the Overview says so.
High-speed buckets have a table of their own, EXPRESS_CENTS, with more regions.
The overrides argument replaces any storage type's price in all regions; the setting express_cents_per_hundred_gb, once
changed, comes in that way (Settings.storage_prices).
"""

from __future__ import annotations

AS_OF = "2026-12-14"
SOURCE = "AWS Price List, offer AmazonS3, first price tier"
DEFAULT_REGION = "us-east-1"

_US_EAST_1: dict[str, float] = {
    "ExpressOneZoneStorage": 0.11,
    "StandardStorage": 0.023,
    "ReducedRedundancyStorage": 0.024,
    "StandardIAStorage": 0.0125,
    "OneZoneIAStorage": 0.01,
    "IntelligentTieringFAStorage": 0.023,
    "IntelligentTieringIAStorage": 0.0125,
    "IntelligentTieringAIAStorage": 0.004,
    "IntelligentTieringAAStorage": 0.0036,
    "IntelligentTieringDAAStorage": 0.00099,
    "GlacierInstantRetrievalStorage": 0.004,
    "GlacierStorage": 0.0036,
    "DeepArchiveStorage": 0.00099,
}

# Storage S3 reports apart from the objects themselves, billed at another type's price (AWS's S3 pricing page:
# small objects in Infrequent Access and Glacier Instant Retrieval are charged as 128 KB; each archived object
# keeps 32 KB at the archive's price and 8 KB at Standard's; objects being restored are charged at Standard's).
BILLED_AS: dict[str, str] = {
    "StandardIASizeOverhead": "StandardIAStorage",
    "OneZoneIASizeOverhead": "OneZoneIAStorage",
    "StandardIAObjectOverhead": "StandardIAStorage",
    "GlacierIRSizeOverhead": "GlacierInstantRetrievalStorage",
    "GlacierObjectOverhead": "GlacierStorage",
    "GlacierS3ObjectOverhead": "StandardStorage",
    "GlacierStagingStorage": "StandardStorage",
    "DeepArchiveObjectOverhead": "DeepArchiveStorage",
    "DeepArchiveS3ObjectOverhead": "StandardStorage",
    "DeepArchiveStagingStorage": "StandardStorage",
    "IntAAObjectOverhead": "GlacierStorage",           # Intelligent-Tiering Archive Access: Glacier Flexible's price
    "IntAAS3ObjectOverhead": "StandardStorage",
    "IntDAAObjectOverhead": "DeepArchiveStorage",
    "IntDAAS3ObjectOverhead": "StandardStorage",
}

# eu-west-1 matched us-east-1 for every type above on AS_OF.
PRICES: dict[str, dict[str, float]] = {"us-east-1": dict(_US_EAST_1), "eu-west-1": dict(_US_EAST_1)}


# High-speed buckets (S3 Express One Zone): US cents for 100 GB a month in each region. AWS's public price list, published
# 2026-12-14, usage type TimedStorage-XZ-ByteHrs, read on 2026-12-26 UTC. A price here is no promise that AWS offers such
# buckets in the region: express.py's zone check is apart from it. A region not listed uses DEFAULT_REGION's.
EXPRESS = "ExpressOneZoneStorage"
EXPRESS_CENTS: dict[str, int] = {
    "us-east-1": 1100, "us-east-2": 1100, "us-west-1": 1260, "us-west-2": 1100, "ca-central-1": 1200,
    "eu-central-1": 1180, "eu-north-1": 1100, "eu-south-1": 1150, "eu-west-1": 1100, "eu-west-2": 1150, "eu-west-3": 1150,
    "af-south-1": 1310, "ap-east-1": 1200, "ap-northeast-1": 1240, "ap-northeast-2": 1200, "ap-northeast-3": 1200,
    "ap-south-1": 1240, "ap-south-2": 1200, "ap-southeast-1": 1200, "ap-southeast-2": 1200, "ap-southeast-3": 1200,
    "ap-southeast-4": 1200, "ap-southeast-7": 1080, "il-central-1": 1200, "sa-east-1": 1940, "sa-west-1": 1210,
}


def price(region: str, storage_type: str, overrides: dict[str, float] | None = None) -> float:
    """rate() as a plain number: 0.0 also when no price is known. An estimate that must tell unknown from free uses rate()."""
    return rate(region, storage_type, overrides) or 0.0


def rate(region: str, storage_type: str, overrides: dict[str, float] | None = None) -> float | None:
    """Dollars per GB-month for one storage type in one region. An explicit zero is a valid override."""
    table = PRICES.get(region, PRICES.get(DEFAULT_REGION, {}))
    if overrides and storage_type in overrides:
        value = overrides[storage_type]
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                return None
    elif storage_type == EXPRESS and region in EXPRESS_CENTS:
        value = EXPRESS_CENTS[region] / 10_000
    elif not isinstance(table, dict):
        return None
    elif storage_type in BILLED_AS and storage_type not in table:
        return rate(region, BILLED_AS[storage_type], overrides)
    else:
        value = table.get(storage_type)
    return value if type(value) in (int, float) and 0 <= value < 1e100 else None


def known_region(region: str, high_speed: bool = False) -> bool:
    """True when the region has its own prices here (otherwise DEFAULT_REGION's are used), for a high-speed bucket or another."""
    return region in (EXPRESS_CENTS if high_speed else PRICES)
