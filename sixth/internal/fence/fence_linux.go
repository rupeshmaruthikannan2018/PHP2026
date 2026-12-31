package fence

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"syscall"
	"unsafe"
)

// Landlock keeps files away. These numbers are the same on every processor.
const (
	sysCreate, sysAdd, sysRestrict = 444, 445, 446

	execute, writeFile, readFile, readDir = 1 << 0, 1 << 1, 1 << 2, 1 << 3
	removeDir, removeFile                 = 1 << 4, 1 << 5
	refer, truncate                       = 1 << 13, 1 << 14
	reading                               = execute | readFile | readDir
	onFiles                               = execute | writeFile | readFile | truncate // rights that a rule for a single file may name

	oPath             = 0x200000
	prNoNewPrivs      = 38
	prSetSeccomp      = 22
	seccompFilterMode = 2
	signalScope       = 1 << 1
)

func abi() int {
	n, _, e := syscall.Syscall(sysCreate, 0, 0, 1)
	if e != 0 {
		return 0
	}
	return int(n)
}

// Can tells whether this system can keep to a policy.
func Can(p Policy) bool { return (!p.Files || abi() >= 3) && (!p.Net || native != 0) }

func enter(p Policy, command []string) error {
	path, err := exec.LookPath(command[0])
	if err != nil {
		return err
	}
	runtime.LockOSThread() // both fences hold for one thread, and for what it becomes
	if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, prNoNewPrivs, 1, 0, 0, 0, 0); e != 0 {
		return e
	}
	if p.Files {
		if err := files(p, command); err != nil {
			return fmt.Errorf("%w: %w", ErrUnavailable, err)
		}
	}
	if p.Net {
		if err := offline(); err != nil {
			return fmt.Errorf("%w: %w", ErrUnavailable, err)
		}
	}
	return syscall.Exec(path, command, os.Environ())
}

func files(p Policy, command []string) error {
	v := abi()
	if v < 3 {
		return errors.New("Landlock is missing or too old")
	}
	all := uint64(1)<<15 - 1
	rules := struct{ fs, net, scope uint64 }{fs: all}
	size := uintptr(8)
	if v >= 6 { // it may not stop programs outside, such as the guard
		rules.scope, size = signalScope, 24
	}
	fd, _, e := syscall.Syscall(sysCreate, uintptr(unsafe.Pointer(&rules)), size, 0)
	if e != 0 {
		return e
	}
	defer syscall.Close(int(fd))
	allow := func(path string, rights uint64) error {
		f, err := syscall.Open(path, oPath|syscall.O_CLOEXEC, 0)
		if err != nil {
			return nil // not there, or not ours to open
		}
		defer syscall.Close(f)
		var st syscall.Stat_t
		if syscall.Fstat(f, &st) != nil {
			return nil
		}
		if st.Mode&syscall.S_IFMT != syscall.S_IFDIR {
			rights &= onFiles
		}
		// The kernel's struct is packed: 8 bytes of rights, 4 of the file.
		var rule [12]byte
		*(*uint64)(unsafe.Pointer(&rule[0])) = rights
		for i := range 4 {
			rule[8+i] = (*[4]byte)(unsafe.Pointer(&f))[i]
		}
		if _, _, e := syscall.Syscall6(sysAdd, fd, 1, uintptr(unsafe.Pointer(&rule[0])), 0, 0, 0); e != 0 {
			return e
		}
		return nil
	}
	write, hidden := places(p, command)
	// A right given to a folder holds for everything in it. So a folder with
	// something hidden inside gets none itself, and its other contents do. Only
	// the names in it can be listed, which is what file servers start with.
	var open func(path string, rights uint64) error
	open = func(path string, rights uint64) error {
		if slices.ContainsFunc(hidden, func(h string) bool { return inside(path, h) }) {
			return nil
		}
		if !slices.ContainsFunc(hidden, func(h string) bool { return inside(h, path) }) {
			return allow(path, rights)
		}
		if err := allow(path, readDir); err != nil {
			return err
		}
		l, err := os.ReadDir(path)
		if err != nil {
			return nil
		}
		for _, x := range l {
			if x.Type()&os.ModeSymlink != 0 {
				continue // what it points to has a place of its own
			}
			if err := open(filepath.Join(path, x.Name()), rights); err != nil {
				return err
			}
		}
		return nil
	}
	if err := open("/", reading); err != nil {
		return err
	}
	for _, w := range write {
		if strings.TrimSpace(w) == "" {
			continue
		}
		if err := open(real(w), all); err != nil {
			return err
		}
	}
	if _, _, e := syscall.RawSyscall(sysRestrict, fd, 0, 0); e != 0 {
		return e
	}
	return nil
}

type bpf struct {
	code   uint16
	jt, jf uint8
	k      uint32
}

// offline lets the program open no socket but the kind that joins two local
// programs through a file. That takes away TCP, UDP and name servers alike.
func offline() error {
	const (
		load, equal, above, give = 0x20, 0x15, 0x35, 0x06
		allowed                  = 0x7fff0000
		refused                  = 0x00050000 | uint32(syscall.EACCES)
		missing                  = 0x00050000 | uint32(syscall.ENOSYS)
		ioUring                  = 425 // it can open sockets by another way
	)
	f := []bpf{
		0:  {load, 0, 0, 4}, // the kind of processor the call is meant for
		1:  {equal, 1, 0, native},
		2:  {give, 0, 0, refused},
		3:  {load, 0, 0, 0},           // the call's number
		4:  {above, 5, 0, 0x40000000}, // the x32 numbers, to 10
		5:  {equal, 5, 0, ioUring},    // to 11
		6:  {equal, 0, 2, socketCall}, // anything else, to 9
		7:  {load, 0, 0, 16},          // the kind of socket
		8:  {equal, 0, 1, syscall.AF_UNIX},
		9:  {give, 0, 0, allowed},
		10: {give, 0, 0, refused},
		11: {give, 0, 0, missing},
	}
	prog := struct {
		n uint16
		f *bpf
	}{uint16(len(f)), &f[0]}
	if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, prSetSeccomp, seccompFilterMode, uintptr(unsafe.Pointer(&prog)), 0, 0, 0); e != 0 {
		return e
	}
	return nil
}
