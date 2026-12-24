package server

import "errors"

// qr draws a QR code: version 5, level L, byte mode, which holds 106 bytes and
// is enough for a local address with a one-time code. true means dark.
func qr(text string) ([][]bool, error) {
	const size, data, ecc = 37, 108, 26
	if len(text) > data-2 {
		return nil, errors.New("the address is too long for a code")
	}
	// Mode (4 bits), length (8 bits), bytes, end mark, padding.
	bits := []byte{0, 1, 0, 0}
	add := func(v byte) {
		for i := 7; i >= 0; i-- {
			bits = append(bits, v>>i&1)
		}
	}
	add(byte(len(text)))
	for i := range len(text) {
		add(text[i])
	}
	bits = append(bits, 0, 0, 0, 0)
	for pad := byte(0xEC); len(bits) < data*8; pad ^= 0xEC ^ 0x11 {
		add(pad)
	}
	code := make([]byte, data, data+ecc)
	for i := range code {
		for _, b := range bits[i*8 : i*8+8] {
			code[i] = code[i]<<1 | b
		}
	}
	code = append(code, remainder(code, ecc)...)

	m, fixed := make([][]bool, size), make([][]bool, size)
	for i := range m {
		m[i], fixed[i] = make([]bool, size), make([]bool, size)
	}
	set := func(x, y int, on bool) {
		if x >= 0 && y >= 0 && x < size && y < size {
			m[y][x], fixed[y][x] = on, true
		}
	}
	for i := range size {
		set(i, 6, i%2 == 0)
		set(6, i, i%2 == 0)
	}
	for _, c := range [][2]int{{3, 3}, {size - 4, 3}, {3, size - 4}} { // corner squares with their white border
		for dy := -4; dy <= 4; dy++ {
			for dx := -4; dx <= 4; dx++ {
				r := max(dx, -dx, dy, -dy)
				set(c[0]+dx, c[1]+dy, r != 2 && r != 4)
			}
		}
	}
	for dy := -2; dy <= 2; dy++ {
		for dx := -2; dx <= 2; dx++ {
			set(30+dx, 30+dy, max(dx, -dx, dy, -dy) != 1)
		}
	}
	format := func(mask int) {
		v := 1<<3 | mask // level L
		r := v
		for range 10 {
			r = r<<1 ^ (r>>9)*0x537
		}
		f := (v<<10 | r) ^ 0x5412
		bit := func(i int) bool { return f>>i&1 == 1 }
		for i := range 6 {
			set(8, i, bit(i))
			set(14-i-9, 8, bit(i+9))
		}
		set(8, 7, bit(6))
		set(8, 8, bit(7))
		set(7, 8, bit(8))
		for i := range 8 {
			set(size-1-i, 8, bit(i))
		}
		for i := 8; i < 15; i++ {
			set(8, size-15+i, bit(i))
		}
		set(8, size-8, true)
	}
	format(0) // reserves the place

	n := 0
	for right := size - 1; right >= 1; right -= 2 {
		if right == 6 {
			right = 5
		}
		for v := range size {
			y := v
			if (right+1)&2 == 0 {
				y = size - 1 - v
			}
			for _, x := range []int{right, right - 1} {
				if !fixed[y][x] {
					m[y][x] = n < len(code)*8 && code[n/8]>>(7-n%8)&1 == 1
					n++
				}
			}
		}
	}
	// Mask 0 only: any mask is valid, and scanners cope with it at this size.
	for y := range size {
		for x := range size {
			if !fixed[y][x] && (x+y)%2 == 0 {
				m[y][x] = !m[y][x]
			}
		}
	}
	return m, nil
}

// remainder computes the Reed-Solomon check bytes.
func remainder(data []byte, n int) []byte {
	mul := func(a, b byte) (r byte) {
		for ; b > 0; b >>= 1 {
			if b&1 == 1 {
				r ^= a
			}
			hi := a >> 7
			a = a<<1 ^ hi*0x1D
		}
		return
	}
	gen := make([]byte, n)
	gen[n-1] = 1
	root := byte(1)
	for range n {
		for j := range gen {
			gen[j] = mul(gen[j], root)
			if j+1 < n {
				gen[j] ^= gen[j+1]
			}
		}
		root = mul(root, 2)
	}
	out := make([]byte, n)
	for _, b := range data {
		f := b ^ out[0]
		copy(out, out[1:])
		out[n-1] = 0
		for j := range out {
			out[j] ^= mul(gen[j], f)
		}
	}
	return out
}
