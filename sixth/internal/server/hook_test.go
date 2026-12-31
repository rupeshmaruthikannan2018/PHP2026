package server

import (
	"encoding/json"
	"testing"
)

func TestCursorNames(t *testing.T) {
	var v HookIn
	if err := json.Unmarshal([]byte(`{"conversation_id":"c1","hook_event_name":"postToolUse","cursor_version":"3","tool_name":"Shell","tool_input":{"command":"ls"},"tool_output":"{\"exitCode\":0}","tool_use_id":"t"}`), &v); err != nil {
		t.Fatal(err)
	}
	v.fromCursor()
	if v.Event != "PostToolUse" || v.Tool != "Bash" || v.Session != "c1" || string(v.Output) != `{"exitCode":0}` {
		t.Errorf("%+v", v)
	}
	no := HookOut{Event: "PreToolUse", Decision: "deny", Why: "x"}.forCursor()
	if no["permission"] != "deny" || no["user_message"] != "x" {
		t.Error(no)
	}
	if ok := (HookOut{Event: "PreToolUse"}).forCursor(); ok["permission"] != "allow" {
		t.Error(ok)
	}
}
