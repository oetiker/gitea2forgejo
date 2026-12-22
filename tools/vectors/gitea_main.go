package main

import (
	"crypto/md5"
	"encoding/base64"
	"encoding/json"
	"os"

	"gitea.dev/modules/secret"
)

type vec struct {
	Key, Plain, Totp, Secret string
}

func main() {
	keys := []string{"g2f-test-key-1", "!#@FDEWREWR&*("}
	plains := []string{"JBSWY3DPEHPK3PXP", "line1\r\nline2", "Bearer abc.def", ""}
	var out []vec
	for _, k := range keys {
		for _, p := range plains {
			m := md5.Sum([]byte(k))
			ct, err := secret.AesEncrypt(m[:], []byte(p))
			if err != nil {
				panic(err)
			}
			s, err := secret.EncryptSecret(k, p)
			if err != nil {
				panic(err)
			}
			out = append(out, vec{k, p, base64.StdEncoding.EncodeToString(ct), s})
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		panic(err)
	}
}
