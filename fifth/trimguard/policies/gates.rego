# The rules a change must pass before it may go into a pull request.
# Add your own with --policy-dir: any file that extends `deny` or `warn` in this package.
package trimguard.gates

import rego.v1

deny contains msg if {
	some c in input.changes
	not c.proof.proved
	msg := {"change": c.title, "message": sprintf("not proved to be safe: %s", [c.proof.reason])}
}

deny contains msg if {
	some c in input.changes
	count(c.broken) > 0
	msg := {"change": c.title, "message": sprintf("%d requests from the logs would now be refused", [count(c.broken)])}
}

deny contains msg if {
	some c in input.changes
	c.blocked != ""
	msg := {"change": c.title, "message": c.blocked}
}

deny contains msg if {
	some c in input.changes
	c.kind in {"edit", "replace-managed", "restore"}
	some old in c.before
	old.Effect == "Deny"
	not old in c.after # an Azure role's NotActions only subtract from that role, so they are not meant here
	msg := {"change": c.title, "message": "a Deny statement was changed"}
}

# Removing a policy also removes its Deny statements, which could widen access granted elsewhere.
deny contains msg if {
	some c in input.changes
	c.kind == "delete"
	some old in c.before
	old.Effect == "Deny"
	msg := {"change": c.title, "message": "the unused policy holds a Deny statement, so it is not deleted"}
}

deny contains msg if {
	some c in input.changes
	some r in input.new_escalations
	r.change == c.title
	msg := {"change": c.title, "message": sprintf("opens a new route: %s", [r.route])}
}

warn contains msg if {
	some c in input.changes
	c.kind != "rbac"
	some s in c.after
	s.Effect == "Allow"
	some a in s.Action
	contains(a, "*")
	"*" in s.Resource
	msg := {"change": c.title, "message": sprintf("%s on every resource is still there", [a])}
}
