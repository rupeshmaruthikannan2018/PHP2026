"""Azure: judging, rewriting and what the logs cannot show."""
import json

import pytest
from conftest import SUB, azure_event, oid, stamp, verdicts

from trimguard import azure

DAYS = range(0, 120, 5)
GROUP = '''
resource "azurerm_resource_group" "shop" {
  name     = "shop"
  location = "westeurope"
}
'''
VM = "Microsoft.Compute/virtualMachines/"


def identity(name, role="Contributor", scope="azurerm_resource_group.shop.id", extra=""):
    given = f'role_definition_id = {role}' if role.startswith("azurerm") else f'role_definition_name = "{role}"'
    return f'''
resource "azurerm_user_assigned_identity" "{name}" {{
  name                = "{name}"
  resource_group_name = azurerm_resource_group.shop.name
  location            = "westeurope"
}}
resource "azurerm_role_assignment" "{name}" {{
  scope        = {scope}
  {given}
  principal_id = azurerm_user_assigned_identity.{name}.principal_id
{extra}}}
'''


def custom(*actions, more=""):
    return f'''
resource "azurerm_role_definition" "r" {{
  name  = "r"
  scope = azurerm_resource_group.shop.id
  permissions {{
    actions = {json.dumps(list(actions))}
{more}  }}
}}
'''


MINE = "azurerm_role_definition.r.role_definition_resource_id"


def every(who, *actions, **kw):
    return [azure_event(who, a, day=d, **kw) for d in DAYS for a in actions]


def one(result):
    assert len(result.changes) == 1, [(c.title, c.blocked) for c in result.changes] + result.skipped
    return result.changes[0]


def test_contributor_becomes_a_custom_role(cloud):
    r, tf = cloud("azure", GROUP + identity("app"), every("app", VM + "write", "Microsoft.Web/sites/write"))
    c = one(r)
    assert not c.blocked and c.proof["proved"] and c.replayed == 2 and not c.broken and c.tier == "review"
    assert "azurerm_role_definition.app_least_privilege.role_definition_resource_id" in tf and "Contributor" not in tf
    v = verdicts(c)
    assert v[VM + "write"] == "used" and v[VM + "delete"] == "unused"
    # Joining a network is checked while the machine is written, and never logged by itself.
    assert v["Microsoft.Network/virtualNetworks/subnets/join/action"] == "blind"
    assert '"*/read"' in tf  # reads are never in the Activity Log


def test_contributor_never_gains_what_it_was_denied(cloud):
    """Contributor subtracts role assignments. The new role must not bring them back."""
    r, _ = cloud("azure", GROUP + identity("app"), every("app", VM + "write"))
    kept = {d.action.lower() for d in one(r).decisions}
    assert "microsoft.authorization/roleassignments/write" not in kept


def test_join_goes_when_nothing_was_ever_written(cloud):
    tf = GROUP + custom(VM + "start/action", "Microsoft.Network/virtualNetworks/subnets/join/action") + identity("a", MINE)
    r, after = cloud("azure", tf, every("a", VM + "start/action"))
    assert verdicts(one(r))["Microsoft.Network/virtualNetworks/subnets/join/action"] == "unused"
    assert "subnets/join" not in after


def test_keys_are_listed_and_logged_but_reads_are_not(cloud):
    keys = "Microsoft.Storage/storageAccounts/listKeys/action"
    tf = GROUP + custom(keys, "Microsoft.Storage/storageAccounts/read", VM + "start/action") + identity("a", MINE)
    r, _ = cloud("azure", tf, every("a", VM + "start/action"))
    v = {k.lower(): x for k, x in verdicts(one(r)).items()}
    assert v[keys.lower()] == "unused" and v["microsoft.storage/storageaccounts/read"] == "blind"


BLOB = "Microsoft.Storage/storageAccounts/blobServices/containers/blobs/"
ACCOUNT = '''
resource "azurerm_storage_account" "files" {
  name                = "files"
  resource_group_name = azurerm_resource_group.shop.name
}
'''
LOGGED = '''
resource "azurerm_monitor_diagnostic_setting" "files" {
  name               = "all"
  target_resource_id = "${azurerm_storage_account.files.id}/blobServices/default"
  enabled_log { category = "StorageRead" }
  enabled_log { category = "StorageWrite" }
  enabled_log { category = "StorageDelete" }
}
'''


def blob(who, action, day, status=200, result="Granted"):
    kind = action.rsplit("/", 1)[-1]
    return {"time": stamp(day), "category": azure.STORAGE_LOGS[kind], "operationName": "X", "statusCode": status,
            "resourceId": f"{SUB}/resourceGroups/shop/providers/Microsoft.Storage/storageAccounts/files/blobServices",
            "identity": {"type": "OAuth", "requester": {"objectId": oid(who)},
                         "authorization": [{"action": BLOB + kind, "result": result}]}}


def test_blob_data_with_and_without_resource_logs(cloud):
    tf = GROUP + ACCOUNT + identity("app", "Storage Blob Data Contributor", "azurerm_storage_account.files.id")
    known = every("app", VM + "start/action")  # ties the object id to the identity
    events = known + [blob("app", "read", d) for d in DAYS]
    r, after = cloud("azure", tf, events)
    assert BLOB + "delete" not in {d.action for c in r.changes for d in c.decisions if d.verdict == "unused"}
    r, after = cloud("azure", tf + LOGGED, events)
    v = verdicts(one(r))
    assert v[BLOB + "read"] == "used" and v[BLOB + "delete"] == "unused" and "Storage Blob Data Contributor" not in after


def test_diagnostic_settings_from_the_command_line_tool(cloud):
    tf = GROUP + ACCOUNT + identity("app", "Storage Blob Data Contributor", "azurerm_storage_account.files.id")
    doc = [{"id": f"{SUB}/resourceGroups/shop/providers/Microsoft.Storage/storageAccounts/files/blobServices/default"
                  "/providers/microsoft.insights/diagnosticSettings/x",
            "logs": [{"categoryGroup": "allLogs", "enabled": True}]}]
    events = every("app", VM + "start/action") + [blob("app", "read", d) for d in DAYS]
    r, _ = cloud("azure", tf, events, evidence=[doc])
    assert verdicts(one(r))[BLOB + "delete"] == "unused"


@pytest.mark.parametrize("extra,why", [('  principal_type = "Group"\n', "group"),
                                       ('  delegated_managed_identity_resource_id = "x"\n', "cross-tenant"),
                                       ("  # trimguard:keep\n", "")])
def test_assignments_left_alone(cloud, extra, why):
    tf = GROUP + identity("app", extra=extra)
    r, after = cloud("azure", tf, every("app", VM + "write"))
    assert not r.changes and after == tf and any(why in s.reason for s in r.skipped)


def test_condition_on_an_assignment_survives(cloud):
    extra = '  condition_version = "2.0"\n  condition = "@Resource[x] StringEquals \'y\'"\n'
    r, after = cloud("azure", GROUP + identity("app", extra=extra), every("app", VM + "write"))
    assert not one(r).blocked and extra in after


def test_role_on_one_resource_uses_its_group(cloud):
    r, after = cloud("azure", GROUP + ACCOUNT + identity("app", scope="azurerm_storage_account.files.id"),
                     every("app", "Microsoft.Storage/storageAccounts/write"))
    assert not one(r).blocked and "scope = azurerm_resource_group.shop.id" in after
    bare = ACCOUNT.replace("azurerm_resource_group.shop.name", '"elsewhere"')
    r, after = cloud("azure", GROUP + bare + identity("app", scope="azurerm_storage_account.files.id"),
                     every("app", "Microsoft.Storage/storageAccounts/write"))
    assert "resource group or higher" in one(r).blocked


def test_custom_role_shared_by_two_uses_both(cloud):
    tf = GROUP + custom(VM + "start/action", VM + "deallocate/action", VM + "delete") + identity("a", MINE) + \
        identity("b", MINE)
    r, after = cloud("azure", tf, every("a", VM + "start/action") + every("b", VM + "deallocate/action"))
    v = verdicts(one(r))
    assert v[VM + "start/action"] == v[VM + "deallocate/action"] == "used" and v[VM + "delete"] == "unused"
    assert f'"{VM}delete"' not in after


def test_not_actions_stay_where_they_matter(cloud):
    tf = GROUP + custom("Microsoft.Compute/*", "Microsoft.Web/*", more=f'    not_actions = ["{VM}delete"]\n') + \
        identity("a", MINE)
    r, after = cloud("azure", tf, every("a", VM + "write"))
    v = verdicts(one(r))
    assert VM + "delete" not in v and one(r).proof["proved"]


def test_routes_to_owner_close(cloud):
    tf = GROUP + identity("deploy") + identity("boss", "Owner") + identity("quiet", "User Access Administrator")
    r, _ = cloud("azure", tf, every("deploy", "Microsoft.Web/serverfarms/write") + every("boss", VM + "start/action")
                 + every("quiet", VM + "start/action"))
    before = {(p["start"], p["goal"]) for p in r.paths_before}
    assert ("Azure identity deploy", azure.ADMIN) in before  # attaches the Owner identity to a machine it makes
    assert ("Azure identity boss", azure.ADMIN) in before and ("Azure identity quiet", azure.ADMIN) in before
    assert not [p for p in r.paths_after if p["goal"] == azure.ADMIN]


def test_other_shape_of_the_activity_log(tmp_path):
    """The shape that a diagnostic setting writes to storage: strings, `identity`, upper case names."""
    e = {"time": stamp(1), "category": "Administrative", "operationName": "MICROSOFT.COMPUTE/VIRTUALMACHINES/WRITE",
         "resultSignature": "Succeeded.", "identity": {
             "authorization": {"action": "Microsoft.Compute/virtualMachines/write",
                               "evidence": {"principalId": oid("x").replace("-", "")}}, "claims": {}}}
    no = {**e, "resultSignature": "Failed.Forbidden", "properties": {"statusCode": "Forbidden"}}
    (tmp_path / "a.json").write_text(json.dumps(e) + "\n" + json.dumps(no) + "\n")
    u = azure.read(tmp_path)
    assert dict(u.seen) == {(oid("x"), VM + "write", None): 1} and u.denied == 1


@pytest.mark.parametrize("entry", [{}, {"category": 7}, {"category": "Administrative", "claims": "{bad"},
                                   {"category": "Administrative", "authorization": [], "claims": {"oid": "x"}},
                                   {"category": "StorageRead", "identity": "x"},
                                   {"category": "AuditEvent", "identity": {"claim": "x"}, "operationName": ["x"]}])
def test_odd_entries_do_not_stop_the_reader(tmp_path, entry):
    (tmp_path / "a.json").write_text(json.dumps([entry, azure_event("a", VM + "write")]))
    assert len(azure.read(tmp_path).seen) == 1


def test_one_unused_delete_in_a_small_role_is_worth_a_change(cloud):
    """Size alone must not hide the permission that can wipe everything."""
    tf = GROUP + ACCOUNT + LOGGED + identity("app", "Storage Blob Data Owner", "azurerm_storage_account.files.id")
    events = every("app", VM + "start/action") + [blob("app", k, d) for d in DAYS for k in ("read", "write")]
    r, after = cloud("azure", tf, events)
    assert verdicts(one(r))[BLOB + "delete"] == "unused" and not one(r).blocked and "Data Owner" not in after


OTHER = "22222222-2222-2222-2222-222222222222"


@pytest.mark.parametrize("scope,extra", [(f'"/subscriptions/{OTHER}"', ""),
                                         ("azurerm_resource_group.shop.id", "  provider = azurerm.dev\n")])
def test_logs_of_one_subscription_say_nothing_about_another(cloud, scope, extra):
    tf = GROUP + identity("app", scope=scope, extra=extra) + \
        f'provider "azurerm" {{\n  alias = "dev"\n  subscription_id = "{OTHER}"\n}}\n'
    r, after = cloud("azure", tf, every("app", VM + "write"))
    assert not r.changes and after == tf and any(OTHER in s.reason for s in r.skipped)


def test_name_that_exists_in_both_planes(cloud):
    """vaults/keys/read is both managing and data work. Seeing one of the two logs must not settle the other."""
    name = "Microsoft.KeyVault/vaults/keys/read"
    assert azure.planes_of(name) == (0, 1)
    both = [n for n, plane in azure._load()["operations"].items() if plane == 2]
    c = azure.Coverage()
    c.usage.shown_since["activity"] = "2026-01-01T00:00:00Z"
    assert both and not any(c.sees(n, ["x"], {VM + "write"})[0] for n in both)


def test_data_half_of_a_wildcard_is_counted():
    """Microsoft.CognitiveServices/* means other things for managing and for data."""
    model = azure.AzureModel.__new__(azure.AzureModel)
    for role in {id(r): r for r in azure._builtin().values() if not r.hold}.values():
        control, data = model.names(role)
        assert model.expand(role.statements) == control | data, role.title


def test_refused_blob_work_comes_back(cloud, tmp_path):
    from test_gcp import again
    tf = GROUP + ACCOUNT + LOGGED + identity("app", "Storage Blob Data Owner", "azurerm_storage_account.files.id")
    first, after = cloud("azure", tf, every("app", VM + "start/action") + [blob("app", "read", d) for d in DAYS])
    assert f'"{BLOB}delete"' not in after and not one(first).blocked
    r, back = again(tmp_path, first, after, every("app", VM + "start/action")
                    + [blob("app", "delete", 125, 403, "Denied")], "azure")
    assert not one(r).blocked, one(r).blocked
    assert [d.action for d in one(r).decisions] == [BLOB + "delete"] and f'"{BLOB}delete"' in back
    assert back.count("trimguard:keep") == 1
    _, last = cloud("azure", back, every("app", VM + "start/action") + [blob("app", "read", d) for d in DAYS])
    assert last == back  # the next run has only the old log, and still leaves it alone
