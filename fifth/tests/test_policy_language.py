"""Wildcards, inclusion and the SMT proof, checked against each other."""
import random
import re

import pytest
import z3

from trimguard import catalog, prove
from trimguard.iam import Statement, covers, expand, match_action, match_resource, parse_policy, touches
from trimguard.prove import never_wider, rbac_never_wider


def S(actions, resources=("*",), effect="Allow", **kw):
    return Statement(effect, tuple(actions), (), tuple(resources), **kw)


@pytest.mark.parametrize("outer,inner,yes", [
    ("*", "anything", True), ("a*", "ab*", True), ("ab*", "a*", False), ("a?c", "abc", True), ("a?c", "a*c", False),
    ("*a*", "ba", True), ("*a", "*b", False), ("a*b*c", "a*c", False), ("a*c", "a*b*c", True), ("??*", "?", False),
    ("??*", "*??", True), ("a", "a", True), ("", "", True), ("*", "", True), ("a*", "?*", False),
])
def test_covers(outer, inner, yes):
    assert covers(outer, inner) is yes


def test_covers_agrees_with_brute_force():
    rng = random.Random(7)
    words = [""] + [a + b + c for a in "ab" for b in ["", "a", "b"] for c in ["", "a", "b"]] + ["abab", "bbaa", "aaaa"]
    for _ in range(3000):
        outer, inner = ("".join(rng.choice("ab*?") for _ in range(rng.randint(1, 5))) for _ in "xy")
        if covers(outer, inner):
            assert all(match_resource(outer, w) for w in words if match_resource(inner, w)), (outer, inner)


def test_policy_variables_never_shrink_by_accident():
    assert not covers("arn:aws:s3:::b/${aws:username}/*", "arn:aws:s3:::b/bob/*")
    assert not covers("arn:aws:s3:::b/x/*", "arn:aws:s3:::b/${aws:username}/*")
    assert match_resource("arn:aws:s3:::b/${aws:username}/*", "arn:aws:s3:::b/bob/1")


def test_partly_known_resources_match_both_ways():
    real = "arn:aws:secretsmanager:us-east-1:1:secret:pay-AbCdEf"
    logged = "arn:aws:secretsmanager:us-east-1:1:secret:pay-??????"
    assert touches(real, logged) and touches(logged, real)
    assert not touches(real, "arn:aws:secretsmanager:us-east-1:1:secret:other-??????")
    assert not touches(real, "*")


def test_actions_ignore_case_resources_do_not():
    assert match_action("S3:getobject", "s3:GetObject")
    assert not match_resource("arn:aws:s3:::Bucket", "arn:aws:s3:::bucket")


def test_proof_accepts_narrower():
    assert never_wider([S(["s3:*"])], [S(["s3:GetObject"], ["arn:aws:s3:::b/*"])])["proved"]


@pytest.mark.parametrize("old,new", [
    ([S(["s3:Get*"])], [S(["s3:*"])]),
    ([S(["s3:GetObject"], ["arn:aws:s3:::a/*"])], [S(["s3:GetObject"], ["arn:aws:s3:::*/*"])]),
    ([S(["s3:*"]), S(["s3:DeleteBucket"], effect="Deny")], [S(["s3:*"])]),
    ([S(["s3:*"], condition='{"Bool":{"aws:SecureTransport":["true"]}}')], [S(["s3:GetObject"])]),
    ([Statement("Allow", (), ("iam:*",), ("*",))], [S(["iam:CreateUser"])]),
    ([Statement("Allow", ("s3:*",), (), (), ("arn:aws:s3:::secret/*",))], [S(["s3:GetObject"], ["arn:aws:s3:::s*"])]),
])
def test_proof_rejects_wider_and_shows_why(old, new):
    r = never_wider(old, new)
    assert not r["proved"] and r["counterexample"]


def test_proof_needs_both_statements_together():
    old = [S(["s3:GetObject"], ["arn:aws:s3:::a/*"]), S(["s3:PutObject"], ["arn:aws:s3:::b/*"])]
    assert never_wider(old, old)["proved"]
    crossed = [S(["s3:GetObject", "s3:PutObject"], ["arn:aws:s3:::a/*", "arn:aws:s3:::b/*"])]
    assert not never_wider(old, crossed)["proved"]


def test_rbac_proof():
    old = [{"apiGroups": [""], "resources": ["pods", "*/scale"], "verbs": ["get", "list"]}]
    assert rbac_never_wider(old, [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}])["proved"]
    assert rbac_never_wider(old, [{"apiGroups": [""], "resources": ["x/scale"], "verbs": ["get"]}])["proved"]
    assert not rbac_never_wider(old, [{"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]}])["proved"]
    named = [{"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["a"], "verbs": ["get"]}]
    assert not rbac_never_wider(named, [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}])["proved"]
    urls = [{"nonResourceURLs": ["/healthz/*"], "verbs": ["get"]}]
    assert not rbac_never_wider(urls, [{"nonResourceURLs": ["*"], "verbs": ["get"]}])["proved"]


def test_catalog_knows_the_blind_spots():
    assert catalog.visibility("s3:GetObject") == ("data", "AWS::S3::Object")
    assert catalog.visibility("s3:DeleteBucket")[0] == "management"
    assert catalog.visibility("s3:ReplicateObject")[0] == "never"
    assert catalog.visibility("bedrock:InvokeModel")[0] == "unsure"
    assert catalog.visibility("iam:PassRole")[0] == "management"  # inferred from the calls that pass a role


def test_data_event_names_are_real_actions():
    missing = [f"{s}:{a}" for s, (_, names) in catalog.DATA_EVENTS.items() for a in names.split()
               if not catalog.canonical(f"{s}:{a}")]
    assert not missing


def test_event_mapping_only_yields_real_actions():
    from trimguard.events import OTHER_ACTIONS, S3_ACTIONS
    names = [f"s3:{a}" for v in S3_ACTIONS.values() for a in v] + [a for v in OTHER_ACTIONS.values() for a in v]
    assert not [n for n in names if not catalog.canonical(n)]


def test_every_managed_policy_parses():
    for doc in catalog.managed_policies().values():
        for s in parse_policy(doc):
            assert s.effect in ("Allow", "Deny") and expand(s) is not None
            assert re.match(r"\w", (s.actions or s.not_actions)[0]) or "*" in (s.actions or s.not_actions)[0]


def _pieces(old, new):
    """The slow path of the prover on its own, which small policies never reach."""
    a, r = z3.String("action"), z3.String("resource")
    denies = [s for s in new if s.effect == "Deny"]
    kept = {s for s in old if s.effect == "Deny"} <= set(denies)
    olds = prove._by_action(old) if kept else []
    question = z3.And(prove._allowed([new[0], *denies], a, r), z3.Not(prove._allowed(old, a, r)))
    return prove._piecewise(question, new[0], a, r, 20000, olds)[0]


@pytest.mark.parametrize("old,new,proved", [
    ([("Allow", "s3:Get*", "arn:aws:s3:::a/*", "")], [("Allow", "s3:GetObject", "arn:aws:s3:::a/b/*", "")], True),
    ([("Allow", "s3:Get*", "arn:aws:s3:::a/*", "")], [("Allow", "s3:GetObject", "arn:aws:s3:::*", "")], False),
    ([("Allow", "s3:Get*", "*", "")], [("Allow", "s3:*", "*", "")], False),
    ([("Allow", "s3:Get*", "*", "")], [("Allow", "s3:GetObject*", "*", "")], True),
    ([("Allow", "s3:*", "*", '{"Bool":{"x":"true"}}')], [("Allow", "s3:GetObject", "*", "")], False),
    ([("Allow", "s3:*", "*", "")], [("Allow", "s3:GetObject", "*", '{"Bool":{"x":"true"}}')], True),
    # The old Deny is gone, so lying inside the old Allow is not enough.
    ([("Allow", "s3:*", "*", ""), ("Deny", "s3:GetObject", "*", "")], [("Allow", "s3:GetObject", "*", "")], False),
])
def test_prover_in_pieces(old, new, proved):
    make = lambda rows: [Statement(e, actions=(a,), resources=(r,), condition=c) for e, a, r, c in rows]
    assert (str(_pieces(make(old), make(new))) == "unsat") is proved
