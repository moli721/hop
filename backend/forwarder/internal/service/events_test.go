package service

import "testing"

// 发布永不阻塞，哪怕页面一直不取；取走后清空，关掉后不再收到。
func TestLiveEventsWaitForThePage(t *testing.T) {
	svc := &Service{events: newLiveEvents()}
	sub := svc.SubscribeEvents()
	defer sub.Close()

	for range 1000 {
		svc.events.publishAudit()
	}
	select {
	case <-sub.Ready():
	default:
		t.Fatal("有变化时应发出提醒")
	}
	if batch := sub.Take(); !batch.Audit || batch.Online {
		t.Fatalf("应只有审计变化: %+v", batch)
	}
	if again := sub.Take(); again.Audit {
		t.Fatalf("取走后应清空: %+v", again)
	}

	sub.Close()
	svc.events.publishAudit()
	if late := sub.Take(); late.Audit {
		t.Fatal("关闭后的订阅不该再收到变化")
	}
}
