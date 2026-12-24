# Replays every request seen in the logs against the old and the new policy.
# Written separately from the Python code on purpose: the two have to agree.
package trimguard.replay

import rego.v1

glob_of(p) := replace(replace(glob.quote_meta(p), `\*`, "*"), `\?`, "?")

# A policy variable such as ${aws:username} can become anything.
open_variables(p) := regex.replace(p, `\$\{[^}]*\}`, "*")

action_match(patterns, action) if {
	some p in patterns
	glob.match(glob_of(lower(p)), null, lower(action))
}

resource_match(patterns, resource) if {
	some p in patterns
	glob.match(glob_of(open_variables(p)), null, resource)
}

# Some logged resources are only partly known (the random end of a secret's ARN)
# and are written as patterns themselves.
resource_match(patterns, resource) if {
	resource != "*"
	regex.match(`[*?]`, resource)
	some p in patterns
	glob.match(glob_of(resource), null, p)
}

action_applies(s, action) if action_match(s.Action, action)

action_applies(s, action) if {
	s.NotAction
	not action_match(s.NotAction, action)
}

resource_applies(_, resource) if resource == null

resource_applies(s, resource) if {
	resource != null
	resource_match(s.Resource, resource)
}

resource_applies(s, resource) if {
	resource != null
	s.NotResource
	not resource_match(s.NotResource, resource)
}

applies(s, r) if {
	action_applies(s, r.action)
	resource_applies(s, r.resource)
}

condition(s) := object.get(s, "Condition", {})

# Every condition set under which the old policy allowed the request needs a
# new statement that allows it under the same conditions, or under none.
broken contains result if {
	some i, c in input.cases
	some r in c.requests
	some old in c.before
	old.Effect == "Allow"
	applies(old, r)
	not still_allowed(c, r, condition(old))
	result := {"case": i, "action": r.action, "resource": r.resource, "count": r.count}
}

still_allowed(c, r, wanted) if {
	some new in c.after
	new.Effect == "Allow"
	applies(new, r)
	condition(new) in [wanted, {}]
}

# --- Kubernetes ---------------------------------------------------------------
in_or_star(list, value) if value in list

in_or_star(list, _) if "*" in list

rule_applies(rule, r) if {
	r.url == ""
	in_or_star(rule.verbs, r.verb)
	in_or_star(rule.apiGroups, r.group)
	resource_in(rule.resources, r.resource)
	name_ok(rule, r.name)
}

rule_applies(rule, r) if {
	r.url != ""
	in_or_star(rule.verbs, r.verb)
	some u in rule.nonResourceURLs
	glob.match(glob_of(u), null, r.url)
}

resource_in(list, resource) if in_or_star(list, resource)

resource_in(list, resource) if concat("/", ["*", split(resource, "/")[1]]) in list

name_ok(rule, _) if count(object.get(rule, "resourceNames", [])) == 0

name_ok(rule, name) if name in rule.resourceNames

name_ok(_, "")

broken_rbac contains result if {
	some i, c in input.rbac
	some r in c.requests
	some old in c.before
	rule_applies(old, r)
	not still_ruled(c, r)
	result := {"case": i, "verb": r.verb, "resource": r.resource, "group": r.group, "name": r.name, "url": r.url}
}

still_ruled(c, r) if {
	some new in c.after
	rule_applies(new, r)
}

# --- Google Cloud and Azure roles --------------------------------------------------
# Plain names are looked up, patterns are matched, and what a role subtracts is taken away.
granted(role, key) if {
	role.names[key]
	not subtracted(role, key)
}

granted(role, key) if {
	some p in role.patterns
	glob.match(glob_of(p), null, key)
	not subtracted(role, key)
}

subtracted(role, key) if {
	some p in role["except"]
	glob.match(glob_of(p), null, key)
}

broken_roles contains result if {
	some i, c in input.roles
	some r in c.requests
	granted(c.before, r.key)
	not granted(c.after, r.key)
	result := {"case": i, "action": r.action, "resource": null, "count": r.count}
}

checked := sum([count(c.requests) | some c in input.cases]) + sum([count(c.requests) | some c in input.rbac])
