package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/pem"
	"errors"
	"fmt"
	"log"
	"net"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// Explicitly provisioned certificates take precedence. A partial or invalid
// installation must never cause an implicit change of identity.
func serverTLS(base string, cfg settings) (*tls.Config, error) {
	cert, key := filepath.Join(base, "fullchain.pem"), filepath.Join(base, "privkey.pem")
	_, ce := os.Lstat(cert)
	_, ke := os.Lstat(key)
	conf := &tls.Config{MinVersion: tls.VersionTLS12}
	if !os.IsNotExist(ce) || !os.IsNotExist(ke) {
		pair, err := tls.LoadX509KeyPair(cert, key)
		if err != nil {
			return nil, err
		}
		conf.Certificates = []tls.Certificate{pair}
		return conf, nil
	}
	if cfg.TLSIP == "" {
		return nil, nil
	}
	dir := filepath.Join(base, "data")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	info := filepath.Join(dir, "connection.txt")
	private, err := serverIdentity(filepath.Join(dir, "tls-key.pem"), info)
	if err != nil {
		return nil, err
	}
	managed := &ipCertificate{key: private, ip: net.ParseIP(cfg.TLSIP).To4()}
	pair, err := managed.current(time.Now())
	if err != nil {
		return nil, err
	}
	digest := sha256.Sum256(pair.Leaf.RawSubjectPublicKeyInfo)
	code := fmt.Sprintf("%s:%d#%s", cfg.TLSIP, cfg.Port, base64.StdEncoding.EncodeToString(digest[:]))
	if err := publishCode(dir, info, code); err != nil {
		return nil, err
	}
	log.Printf("HTTPS client setup (verify out of band) %s  [%s]", code, info)
	conf.GetCertificate = func(*tls.ClientHelloInfo) (*tls.Certificate, error) { return managed.current(time.Now()) }
	return conf, nil
}

func publishCode(dir, path, code string) error {
	f, err := os.CreateTemp(dir, "connection-*.tmp")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, err = f.WriteString(code + "\n")
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Rename(f.Name(), path)
}

func serverIdentity(path, info string) (*ecdsa.PrivateKey, error) {
	stat, err := os.Lstat(path)
	if os.IsNotExist(err) {
		if _, err := os.Lstat(info); !os.IsNotExist(err) {
			return nil, errors.New("missing tls-key.pem; restore the server key before restarting")
		}
		key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if err != nil {
			return nil, err
		}
		der, err := x509.MarshalPKCS8PrivateKey(key)
		if err != nil {
			return nil, err
		}
		// Exclusive creation also prevents competing starts from replacing a key.
		f, err := createPrivateFile(path)
		if err != nil {
			return nil, err
		}
		if stat, statErr := f.Stat(); statErr != nil || !privatePermissions(path, stat) {
			f.Close()
			return nil, errors.New("cannot protect tls-key.pem on this filesystem")
		}
		err = pem.Encode(f, &pem.Block{Type: "PRIVATE KEY", Bytes: der})
		if err == nil {
			err = f.Sync()
		}
		closeErr := f.Close()
		if err != nil {
			return nil, err
		}
		return key, closeErr
	}
	if err != nil {
		return nil, err
	}
	if !stat.Mode().IsRegular() || !privatePermissions(path, stat) {
		return nil, errors.New("tls-key.pem must be a private regular file (0600 on Linux)")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	block, rest := pem.Decode(data)
	if block == nil || block.Type != "PRIVATE KEY" || len(rest) != 0 {
		return nil, errors.New("invalid tls-key.pem")
	}
	k, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	key, ok := k.(*ecdsa.PrivateKey)
	if !ok || key.Curve != elliptic.P256() {
		return nil, errors.New("expected P-256 in tls-key.pem")
	}
	return key, nil
}

// Certificates are short-lived and in memory. The private key and its SPKI
// pin stay stable across restarts, renewals and changes to the public IP.
type ipCertificate struct {
	mu   sync.Mutex
	key  *ecdsa.PrivateKey
	ip   net.IP
	pair *tls.Certificate
}

func (m *ipCertificate) current(now time.Time) (*tls.Certificate, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.pair != nil && !now.Before(m.pair.Leaf.NotBefore) && now.Add(7*24*time.Hour).Before(m.pair.Leaf.NotAfter) {
		return m.pair, nil
	}
	tmpl := &x509.Certificate{Subject: pkix.Name{CommonName: "ZanDesk"}, IPAddresses: []net.IP{m.ip},
		NotBefore: now.Add(-5 * time.Minute), NotAfter: now.Add(30 * 24 * time.Hour),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &m.key.PublicKey, m.key)
	if err != nil {
		return nil, err
	}
	leaf, err := x509.ParseCertificate(der)
	if err != nil {
		return nil, err
	}
	m.pair = &tls.Certificate{Certificate: [][]byte{der}, PrivateKey: m.key, Leaf: leaf}
	return m.pair, nil
}
