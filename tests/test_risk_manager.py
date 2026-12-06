import unittest
from app.core.models import RiskState
from app.risk.manager import RiskLimits, RiskManager


def _state(starting_equity=100.0, realized_pnl=0.0):
    return RiskState(day='2026-01-01', starting_equity=starting_equity, realized_pnl=realized_pnl)


class SetMarketHealthReasonTest(unittest.TestCase):
    '''Bug 3：行情原因不得覆盖每日亏损/一键停止原因，恢复时不得残留过期行情原因。'''

    def setUp(self):
        self.risk = RiskManager(RiskLimits(max_daily_loss=0.03))

    def test_market_unhealthy_does_not_clobber_daily_loss_reason(self):
        state = _state(realized_pnl=-10.0)  # 超过 3% 亏损阈值
        self.risk.update_daily_loss(state)
        self.assertTrue(state.reduce_only)
        daily_reason = state.reason
        self.assertIn('每日最大亏损', daily_reason)

        self.risk.set_market_health(state, False)
        self.assertEqual(state.reason, daily_reason, '行情异常不应覆盖每日亏损原因')
        self.assertTrue(state.open_disabled)

    def test_market_recovery_keeps_daily_loss_reason_not_market_reason(self):
        state = _state(realized_pnl=-10.0)
        self.risk.update_daily_loss(state)
        self.risk.set_market_health(state, False)
        self.risk.set_market_health(state, True)
        self.assertTrue(state.reduce_only)
        self.assertTrue(state.open_disabled)
        self.assertNotIn('行情连接异常', state.reason, '恢复后不应残留过期行情原因')

    def test_market_cycle_clears_when_no_other_restriction(self):
        state = _state()
        self.risk.set_market_health(state, False)
        self.assertEqual(state.reason, RiskManager._MARKET_UNHEALTHY_REASON)
        self.assertTrue(state.open_disabled)
        self.risk.set_market_health(state, True)
        self.assertEqual(state.reason, '')
        self.assertFalse(state.open_disabled)

    def test_kill_switch_reason_preserved_through_market_cycle(self):
        state = _state()
        self.risk.activate_kill_switch(state, reason='用户一键停止')
        self.risk.set_market_health(state, False)
        self.assertEqual(state.reason, '用户一键停止', '行情异常不应覆盖一键停止原因')
        self.risk.set_market_health(state, True)
        self.assertEqual(state.reason, '用户一键停止', '恢复时仍生效的一键停止原因应保留')


class DailyLossThresholdConsistencyTest(unittest.TestCase):
    '''Bug 4：update_daily_loss 与 reset_kill_switch 必须使用同一亏损阈值（含负权益）。'''

    def setUp(self):
        self.risk = RiskManager(RiskLimits(max_daily_loss=0.03))

    def test_reset_does_not_stick_with_zero_loss_on_negative_equity(self):
        # 起始权益为负（爆仓后），未实现新亏损时，reset 不应把只减仓锁死
        state = _state(starting_equity=-100.0, realized_pnl=0.0)
        state.kill_switch = True
        self.risk.reset_kill_switch(state)
        self.assertFalse(state.reduce_only, '零亏损时不应锁死只减仓')

    def test_update_and_reset_threshold_match_for_positive_and_negative_equity(self):
        for starting_equity in (100.0, -100.0, 50.0, -50.0):
            for realized_pnl in (-10.0, -4.0, -3.0, -1.0, 0.0, 2.0):
                with self.subTest(equity=starting_equity, pnl=realized_pnl):
                    triggered = _state(starting_equity, realized_pnl)
                    self.risk.update_daily_loss(triggered)
                    recomputed = _state(starting_equity, realized_pnl)
                    recomputed.kill_switch = True
                    self.risk.reset_kill_switch(recomputed)
                    self.assertEqual(
                        triggered.reduce_only, recomputed.reduce_only,
                        f'equity={starting_equity} pnl={realized_pnl}: update_daily_loss 与 reset_kill_switch 判定不一致')


if __name__ == '__main__':
    unittest.main()
