"""The DEPA-style electronic contract: machine-readable terms signed by every party."""

from .crypto import digest, verify_detached


class ContractError(Exception):
    pass


def body(contract):
    return {k: v for k, v in contract.items() if k != "signatures"}


def contract_hash(contract):
    return digest(body(contract))


def sign_contract(terms, signers):
    """`signers` maps a party id to its Signer."""
    return {**terms, "signatures": {
        party: signer.sign_detached(terms) for party, signer in signers.items()}}


def check_contract(contract):
    terms = body(contract)
    parties = {contract["consumer"]["id"]: contract["consumer"]["key"]}
    parties.update((p["id"], p["key"]) for p in contract["providers"])
    for party, key in parties.items():
        if not verify_detached(key, terms, contract["signatures"].get(party, "")):
            raise ContractError(f"{party} has not signed these terms")


def dimension(contract):
    """Model weights: a bias, one per number, one per listed category."""
    return 1 + sum(len(f["values"]) if "values" in f else 1 for f in contract["features"])
