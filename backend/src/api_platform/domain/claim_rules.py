"""Approved claim action and identity-version vocabulary; no framework dependencies."""

CLAIM_ACTIONS = frozenset(
    {"data.publish.manage", "data.claim", "data.claim.read", "data.claim.payload.read"}
)
CLAIM_IDENTITY_VERSION = "claim-jcs-1"
