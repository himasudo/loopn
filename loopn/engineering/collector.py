"""Compatibility exports: the CI collector lives in `loopn.publish.collector`."""
from loopn.publish.collector import CheckoutEvidence, GitHubCICollector, positive

__all__ = ["CheckoutEvidence", "GitHubCICollector", "positive"]
