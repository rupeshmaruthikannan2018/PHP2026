#include "textflag.h"

// func dot4wide(x, w *float32, n int, out *[32]float32)
// Four products of x with the rows w, w+n, w+2n and w+3n. n is a multiple of 16.
TEXT ·dot4wide(SB), NOSPLIT, $0-32
	MOVD x+0(FP), R0
	MOVD w+8(FP), R1
	MOVD n+16(FP), R2
	MOVD out+24(FP), R3
	ADD  R2<<2, R1, R4
	ADD  R2<<2, R4, R5
	ADD  R2<<2, R5, R6
	VEOR V0.B16, V0.B16, V0.B16
	VEOR V1.B16, V1.B16, V1.B16
	VEOR V2.B16, V2.B16, V2.B16
	VEOR V3.B16, V3.B16, V3.B16
	VEOR V4.B16, V4.B16, V4.B16
	VEOR V5.B16, V5.B16, V5.B16
	VEOR V6.B16, V6.B16, V6.B16
	VEOR V7.B16, V7.B16, V7.B16
loop:
	VLD1.P 32(R0), [V16.S4, V17.S4]
	VLD1.P 32(R1), [V18.S4, V19.S4]
	VLD1.P 32(R4), [V20.S4, V21.S4]
	VLD1.P 32(R5), [V22.S4, V23.S4]
	VLD1.P 32(R6), [V24.S4, V25.S4]
	VFMLA V16.S4, V18.S4, V0.S4
	VFMLA V17.S4, V19.S4, V4.S4
	VFMLA V16.S4, V20.S4, V1.S4
	VFMLA V17.S4, V21.S4, V5.S4
	VFMLA V16.S4, V22.S4, V2.S4
	VFMLA V17.S4, V23.S4, V6.S4
	VFMLA V16.S4, V24.S4, V3.S4
	VFMLA V17.S4, V25.S4, V7.S4
	SUBS $8, R2, R2
	BGT  loop
	// The sums of the lanes, added up in Go.
	VST1.P [V0.S4, V1.S4, V2.S4, V3.S4], 64(R3)
	VST1 [V4.S4, V5.S4, V6.S4, V7.S4], (R3)
	RET
