package engine

import (
	"fmt"
	"slices"
)

// weaker lists, in plain words, what a change of settings takes away from the
// protection. Settings can be changed by anything that runs as the person, and
// by an imported file, so nothing here happens in silence.
func weaker(old, now Config) (out []string) {
	off := func(was, is bool, text string) {
		if was && !is {
			out = append(out, text)
		}
	}
	off(old.HideSecrets, now.HideSecrets, "Keys and passwords are no longer hidden from the assistant.")
	off(old.CutOrders, now.CutOrders, "Planted instructions are no longer taken out of replies.")
	off(old.WarnModel, now.WarnModel, "The assistant is no longer warned about suspicious text.")
	off(old.LogArguments, now.LogArguments, "The log no longer holds what calls contained.")
	off(old.HidePersonal, now.HidePersonal, "Card, account and identity numbers are no longer hidden.")
	off(old.CheckPackages, now.CheckPackages, "Packages are no longer looked up before a server starts.")
	off(old.Isolate, now.Isolate, "New local servers may start without a fence.")
	if now.PackageDays < old.PackageDays {
		out = append(out, fmt.Sprintf("New versions of packages wait %d days instead of %d.", now.PackageDays, old.PackageDays))
	}
	for name, l := range map[string][2]int{"equal calls": {old.RepeatLimit, now.RepeatLimit}, "calls in ten minutes": {old.CallLimit, now.CallLimit}} {
		if l[0] > 0 && (l[1] == 0 || l[1] > l[0]) {
			out = append(out, "The limit for "+name+" was raised or removed.")
		}
	}
	for _, p := range old.PrivatePaths {
		if !slices.Contains(now.PrivatePaths, p) {
			out = append(out, "Files like "+p+" are no longer private.")
		}
	}
	if len(now.Traps) < len(old.Traps) {
		out = append(out, "A trap key was removed.")
	}
	if now.Judge.URL != "" && now.Judge.URL != old.Judge.URL {
		out = append(out, "A language model at "+now.Judge.URL+" may let calls through that would have been a question.")
	}
	has := func(l []Rule, r Rule) bool {
		return slices.ContainsFunc(l, func(x Rule) bool { x.Note, r.Note = "", ""; return x == r })
	}
	for _, r := range now.Rules {
		if r.Action == "allow" && !has(old.Rules, r) {
			end := ", with no end"
			if !r.Until.IsZero() {
				end = " until " + r.Until.Format("2 Jan 2006 15:04")
			}
			out = append(out, fmt.Sprintf("%s on %s is allowed without a question%s.", r.Tool, r.Server, end))
		}
	}
	for _, r := range old.Rules {
		if r.Action != "allow" && !has(now.Rules, r) {
			out = append(out, fmt.Sprintf("The rule to %s %s on %s is gone.", r.Action, r.Tool, r.Server))
		}
	}
	for who, p := range old.Profiles {
		if n := now.Profiles[who]; !n.covers(p) {
			out = append(out, "The limits for "+who+" were loosened.")
		}
	}
	slices.Sort(out)
	return
}
