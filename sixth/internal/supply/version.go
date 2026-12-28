package supply

import (
	"strconv"
	"strings"
)

// numbers reads the leading numbers of a version: 1.2.3-beta gives 1, 2, 3.
func numbers(v string) (out []int) {
	for _, p := range strings.Split(strings.TrimPrefix(strings.TrimSpace(v), "v"), ".") {
		i := 0
		for i < len(p) && p[i] >= '0' && p[i] <= '9' {
			i++
		}
		n, err := strconv.Atoi(p[:i])
		if err != nil {
			break
		}
		if out = append(out, n); i < len(p) {
			break
		}
	}
	return
}

func compare(a, b []int) int {
	for i := range max(len(a), len(b)) {
		x, y := 0, 0
		if i < len(a) {
			x = a[i]
		}
		if i < len(b) {
			y = b[i]
		}
		if x != y {
			return x - y
		}
	}
	return 0
}

func newer(a, b string) bool { return compare(numbers(a), numbers(b)) > 0 }

// within tells whether a version is inside a simple range: 1, 1.2, ^1.2.3,
// ~1.2, >=1.2,<2. Anything else is not understood and matches nothing.
func within(want, v string) bool {
	n := numbers(v)
	for _, w := range strings.FieldsFunc(want, func(r rune) bool { return r == ',' || r == ' ' }) {
		i := 0
		for i < len(w) && strings.IndexByte("^~<>=!v", w[i]) >= 0 {
			i++
		}
		op, m := strings.Trim(w[:i], "v"), numbers(w[i:])
		if len(m) == 0 {
			return false
		}
		c := compare(n, m)
		same := func(k int) bool { // the first k numbers are equal
			for j := range k {
				if j >= len(n) || j >= len(m) || n[j] != m[j] {
					return false
				}
			}
			return true
		}
		ok := false
		switch op {
		case "", "=", "==":
			ok = same(len(m))
		case "^":
			k := 1
			for k < len(m) && m[k-1] == 0 {
				k++
			}
			ok = c >= 0 && same(k)
		case "~":
			ok = c >= 0 && same(min(2, len(m)))
		case "~=":
			ok = c >= 0 && same(max(1, len(m)-1))
		case ">=":
			ok = c >= 0
		case ">":
			ok = c > 0
		case "<=":
			ok = c <= 0
		case "<":
			ok = c < 0
		case "!=":
			ok = c != 0
		}
		if !ok {
			return false
		}
	}
	return true
}
