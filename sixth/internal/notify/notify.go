// Package notify brings a question to the person's attention.
package notify

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

// Window opens url in a small app window of an installed browser, or in the
// default browser when there is none. A desktop notification goes out too.
func Window(url, title, text string) error {
	Desktop(title, text)
	for _, b := range browsers() {
		if p, err := exec.LookPath(b); err == nil {
			if err := start(p, "--app="+url, "--window-size=520,760"); err == nil {
				return nil
			}
		}
	}
	return Open(url)
}

// Open shows url in the default browser.
func Open(url string) error {
	switch runtime.GOOS {
	case "windows":
		return start("rundll32", "url.dll,FileProtocolHandler", url)
	case "darwin":
		return start("open", url)
	}
	if os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
		return errors.New("this computer has no screen; open the dashboard yourself or set unattended in the settings")
	}
	return start("xdg-open", url)
}

func browsers() []string {
	switch runtime.GOOS {
	case "windows":
		var out []string
		for _, d := range []string{os.Getenv("ProgramFiles(x86)"), os.Getenv("ProgramFiles"), os.Getenv("LocalAppData")} {
			if d != "" {
				out = append(out, filepath.Join(d, `Microsoft\Edge\Application\msedge.exe`), filepath.Join(d, `Google\Chrome\Application\chrome.exe`))
			}
		}
		return out
	case "darwin":
		return []string{"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"}
	}
	if os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
		return nil
	}
	return []string{"google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"}
}

// Desktop shows a system notification where that needs no extra software.
// The texts are passed as arguments, never as code.
func Desktop(title, text string) {
	switch runtime.GOOS {
	case "darwin":
		_ = start("osascript", "-e", "on run a", "-e", "display notification (item 2 of a) with title (item 1 of a) sound name \"Ping\"", "-e", "end run", title, text)
	case "linux":
		_ = start("notify-send", "--urgency=critical", "--", title, text)
	}
}

func start(name string, args ...string) error {
	c := exec.Command(name, args...)
	if err := c.Start(); err != nil {
		return err
	}
	go func() { _ = c.Wait() }()
	return nil
}
