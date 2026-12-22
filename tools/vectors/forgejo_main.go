package main

import (
	"encoding/hex"
	"encoding/json"
	"os"

	"forgejo.org/modules/keying"
)

type vec struct {
	Key, Context, Column string
	ID                   int64
	Plain, Cipher        string
}

func main() {
	key := os.Args[1] // keying.Init panics when re-initialised with another key: one key per process
	keying.Init([]byte(key))
	ctxs := []struct {
		name string
		k    keying.Context
		col  string
	}{
		{"totp", keying.TOTP, "secret"},
		{"action_secret", keying.ActionSecret, "data"},
		{"webhook", keying.Webhook, "header_authorization_encrypted"},
	}
	var out []vec
	for _, c := range ctxs {
		for _, id := range []int64{1, 4242} {
			for _, p := range []string{"JBSWY3DPEHPK3PXP", "line1\nline2"} {
				ct := c.k.Encrypt([]byte(p), keying.ColumnAndID(c.col, id))
				out = append(out, vec{key, c.name, c.col, id, p, hex.EncodeToString(ct)})
			}
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		panic(err)
	}
}
