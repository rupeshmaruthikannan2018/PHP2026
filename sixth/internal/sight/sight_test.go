package sight

import (
	"image"
	"image/color"
	"testing"
	"time"
)

// Pictures made to keep the guard busy must end in time.
func TestPatience(t *testing.T) {
	for name, black := range map[string]func(x, y int) bool{
		"dots":    func(x, y int) bool { return x%8 < 3 && y%9 < 7 },
		"grid":    func(x, y int) bool { return x%20 == 0 || y%20 == 0 },
		"stripes": func(_, y int) bool { return y%9 < 5 },
		"noise":   func(x, y int) bool { return (x*7919^y*104729)*2654435761>>16&3 == 0 },
	} {
		m := image.NewGray(image.Rect(0, 0, 1800, 1800))
		for y := range 1800 {
			for x := range 1800 {
				if !black(x, y) {
					m.SetGray(x, y, color.Gray{Y: 255})
				}
			}
		}
		start := time.Now()
		_, whole := Read(m)
		if d := time.Since(start); d > 3*patience {
			t.Errorf("%s took %v", name, d)
		} else if d > patience && whole {
			t.Errorf("%s was not finished, but nobody is told", name)
		}
	}
}

func TestEmptyPictures(t *testing.T) {
	for _, r := range []image.Rectangle{{}, image.Rect(0, 0, 1, 1), image.Rect(0, 0, 5000, 2), image.Rect(-40, -40, 40, 40)} {
		if l, whole := Read(image.NewNRGBA(r)); len(l) > 0 || !whole {
			t.Errorf("%v: %v %v", r, l, whole)
		}
	}
}
