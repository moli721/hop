package model

import (
	"errors"
	"fmt"
	"strings"
	"time"
)

type SingBoxProtocol string

const (
	SingBoxSS2022       SingBoxProtocol = "ss2022"
	SingBoxAnyTLS       SingBoxProtocol = "anytls"
	SingBoxVLESSReality SingBoxProtocol = "vless-reality"
	SingBoxHysteria2    SingBoxProtocol = "hysteria2"
	SingBoxTUIC         SingBoxProtocol = "tuic"
	SingBoxTrojan       SingBoxProtocol = "trojan"
	SingBoxVMess        SingBoxProtocol = "vmess"
	SingBoxVLESSTLS     SingBoxProtocol = "vless-tls"
)

func (p SingBoxProtocol) Valid() bool {
	switch p {
	case SingBoxSS2022, SingBoxAnyTLS, SingBoxVLESSReality, SingBoxHysteria2,
		SingBoxTUIC, SingBoxTrojan, SingBoxVMess, SingBoxVLESSTLS:
		return true
	default:
		return false
	}
}

type SingBoxSource string

const (
	SingBoxManaged  SingBoxSource = "managed"
	SingBoxExternal SingBoxSource = "external"
)

// SingBoxLimitPending is why a speed limit is not in force while it was saved
// but has yet to reach the machine.
const SingBoxLimitPending = "还没有设置到机器上，稍后会自动重试"

type SingBoxStatus string

const (
	SingBoxStatusUnknown   SingBoxStatus = "unknown"
	SingBoxStatusRunning   SingBoxStatus = "running"
	SingBoxStatusStopped   SingBoxStatus = "stopped"
	SingBoxStatusExhausted SingBoxStatus = "exhausted"
	SingBoxStatusExpired   SingBoxStatus = "expired"
	SingBoxStatusError     SingBoxStatus = "error"
)

var (
	ErrSingBoxName           = errors.New("请填写代理节点名称")
	ErrSingBoxProtocol       = errors.New("不支持这种代理协议")
	ErrSingBoxPort           = errors.New("端口必须在 1–65535 之间")
	ErrSingBoxQuota          = errors.New("流量额度不能是负数；0 表示不限量")
	ErrSingBoxQuotaBelowUsed = errors.New("额度不能低于本周期已经用掉的流量")
	ErrSingBoxRate           = errors.New("限速必须在 1–100000 Mbps 之间；0 表示不限速")
	ErrSingBoxPeriod         = errors.New("结束时间必须晚于开始时间")
	ErrSingBoxNode           = errors.New("请选择代理节点所在的机器")
)

// SingBoxAddress is where clients reach a proxy node. A blank family follows
// the machine's own addresses, a blank host is the machine's, and port 0 is
// the port the node listens on.
type SingBoxAddress struct {
	AddressFamily string `json:"address_family"`
	PublicHost    string `json:"public_host"`
	PublicPort    int    `json:"public_port"`
}

type SingBoxUser struct {
	ID       int64           `json:"id"`
	NodeID   int64           `json:"node_id"`
	Name     string          `json:"name"`
	Protocol SingBoxProtocol `json:"protocol"`
	Port     int             `json:"port"`
	Enabled  bool            `json:"enabled"`
	Source   SingBoxSource   `json:"source"`
	Status   SingBoxStatus   `json:"status"`

	ServiceName  string `json:"service_name"`
	ConfigPath   string `json:"config_path"`
	ExternalPath string `json:"external_path,omitempty"`
	ConfigBlob   []byte `json:"-"`

	BaseQuotaBytes   int64      `json:"base_quota_bytes"`
	TopUpBytes       int64      `json:"top_up_bytes"`
	UsedIn           int64      `json:"used_in"`
	UsedOut          int64      `json:"used_out"`
	RawIn            int64      `json:"-"`
	RawOut           int64      `json:"-"`
	PeriodStartedAt  time.Time  `json:"period_started_at"`
	PeriodEndsAt     time.Time  `json:"period_ends_at"`
	PeriodDays       int        `json:"period_days"`
	ExpiresAt        time.Time  `json:"expires_at"`
	QuotaPausedAt    *time.Time `json:"quota_paused_at,omitempty"`
	UploadLimitBps   int64      `json:"upload_limit_bps"`
	DownloadLimitBps int64      `json:"download_limit_bps"`
	RateLimitError   string     `json:"rate_limit_error,omitempty"`
	SingBoxAddress
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
}

func (u *SingBoxUser) Validate() error {
	if strings.TrimSpace(u.Name) == "" {
		return ErrSingBoxName
	}
	if !u.Protocol.Valid() {
		return ErrSingBoxProtocol
	}
	if u.Port < 1 || u.Port > 65535 {
		return ErrSingBoxPort
	}
	if u.NodeID <= 0 {
		return ErrSingBoxNode
	}
	if u.BaseQuotaBytes < 0 {
		return ErrSingBoxQuota
	}
	if !validRate(u.UploadLimitBps) || !validRate(u.DownloadLimitBps) {
		return ErrSingBoxRate
	}
	if !u.PeriodEndsAt.After(u.PeriodStartedAt) {
		return ErrSingBoxPeriod
	}
	if u.PeriodDays < 1 || u.PeriodDays > 3650 {
		return ErrSingBoxPeriod
	}
	return nil
}

func validRate(value int64) bool {
	return value == 0 || (value >= 1_000_000 && value <= 100_000_000_000)
}

func (u *SingBoxUser) QuotaBytes() int64 {
	if u.BaseQuotaBytes == 0 {
		return 0
	}
	if u.TopUpBytes > 0 && u.BaseQuotaBytes > (1<<63-1)-u.TopUpBytes {
		return 1<<63 - 1
	}
	return u.BaseQuotaBytes + u.TopUpBytes
}

func (u *SingBoxUser) UsedBytes() int64 {
	if u.UsedIn > (1<<63-1)-u.UsedOut {
		return 1<<63 - 1
	}
	return u.UsedIn + u.UsedOut
}

func (u *SingBoxUser) RemainingBytes() int64 {
	if u.QuotaBytes() == 0 {
		return 0
	}
	remaining := u.QuotaBytes() - u.UsedBytes()
	if remaining < 0 {
		return 0
	}
	return remaining
}

func (u *SingBoxUser) String() string { return fmt.Sprintf("%s/%s:%d", u.Name, u.Protocol, u.Port) }
