package singbox

import (
	"bytes"
	"encoding/json"
	"io"
	"net"
	"strings"
)

// ClientParameters preserves legacy client-only values that were already
// captured before direct host-config export became the default. They are
// sealed with the bundle, never written to the server inbound, and contain no
// credentials.
type ClientParameters struct {
	SNI         string `json:"sni"`
	Insecure    bool   `json:"insecure"`
	Fingerprint string `json:"fingerprint"`
}

// Every explicit profile specifies all three settings. Missing/null flags must
// not silently disable verification or erase a previously saved choice.
func (p *ClientParameters) UnmarshalJSON(raw []byte) error {
	var wire struct {
		SNI         *string `json:"sni"`
		Insecure    *bool   `json:"insecure"`
		Fingerprint *string `json:"fingerprint"`
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if dec.Decode(&wire) != nil || wire.SNI == nil || wire.Insecure == nil || wire.Fingerprint == nil {
		return exportError("客户端参数必须完整提供 SNI、证书校验和指纹设置")
	}
	var extra any
	if dec.Decode(&extra) != io.EOF {
		return exportError("客户端参数格式无效")
	}
	*p = ClientParameters{SNI: *wire.SNI, Insecure: *wire.Insecure, Fingerprint: *wire.Fingerprint}
	return p.Validate()
}

func (p ClientParameters) Validate() error {
	if p.SNI != "" && !validServerName(p.SNI) {
		return exportError("SNI 必须是有效的主机名或 IP 地址")
	}
	switch p.Fingerprint {
	case "", "chrome", "firefox", "edge", "safari", "360", "qq", "ios", "android", "random", "randomized":
	default:
		return exportError("不支持的 TLS 指纹")
	}
	return nil
}

func validServerName(value string) bool {
	if len(value) == 0 || len(value) > 253 {
		return false
	}
	if net.ParseIP(value) != nil {
		return true
	}
	name := strings.TrimSuffix(value, ".")
	for _, label := range strings.Split(name, ".") {
		if len(label) == 0 || len(label) > 63 || label[0] == '-' || label[len(label)-1] == '-' {
			return false
		}
		for _, ch := range label {
			if !(ch >= 'a' && ch <= 'z' || ch >= 'A' && ch <= 'Z' || ch >= '0' && ch <= '9' || ch == '-') {
				return false
			}
		}
	}
	return true
}

// ValidateClientParameters ensures explicit choices can be faithfully exported.
func (b *Bundle) ValidateClientParameters(p ClientParameters) error {
	if err := p.Validate(); err != nil {
		return err
	}
	in, err := b.clientInbound()
	if err != nil {
		return err
	}
	if in.TLS == nil || !in.TLS.Enabled {
		return exportError("该节点未启用 TLS，不能设置 TLS 客户端参数")
	}
	if in.TLS.Reality != nil && in.TLS.Reality.Enabled {
		return exportError("Reality 不支持此客户端参数覆盖")
	}
	if in.Type == "shadowsocks" {
		return exportError("该协议不支持 TLS 客户端参数")
	}
	if p.Fingerprint != "" && (in.Type == "tuic" || in.Type == "hysteria2") {
		return exportError("QUIC 节点不支持 uTLS 指纹")
	}
	return nil
}

func (b *Bundle) clientInbound() (*exportInbound, error) {
	if b == nil {
		return nil, exportError("节点配置无效")
	}
	var server struct {
		Inbounds []exportInbound `json:"inbounds"`
	}
	if json.Unmarshal(b.Config, &server) != nil {
		return nil, exportError("原节点配置格式无效")
	}
	var found *exportInbound
	for i := range server.Inbounds {
		if server.Inbounds[i].Port == b.Port {
			if found != nil {
				return nil, exportError("同一端口存在多个入站配置")
			}
			found = &server.Inbounds[i]
		}
	}
	if found == nil {
		return nil, exportError("原配置中未找到节点入站")
	}
	return found, nil
}
