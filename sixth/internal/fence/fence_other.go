//go:build !linux && !darwin

package fence

// Can tells whether this system can keep to a policy.
func Can(Policy) bool { return false }

func enter(Policy, []string) error { return ErrUnavailable }
