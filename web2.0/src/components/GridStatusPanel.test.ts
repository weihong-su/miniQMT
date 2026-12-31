import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import GridStatusPanel from './GridStatusPanel.vue'
import { useGridStore } from '../stores/grid'
import type { GridSession } from '../types'

describe('外部清仓的网格盈亏展示', () => {
  beforeEach(() => { setActivePinia(createPinia()) })

  function session(pending: boolean): GridSession {
    return {
      session_id: 7, stock_code: '600002.SH', status: 'stopped',
      center_price: 10.0, current_center_price: 10.0,
      current_investment: 0, max_investment: 50000,
      trade_count: 1, buy_count: 1, sell_count: 0,
      profit_ratio: 0, grid_profit: 0, deviation_ratio: 0,
      start_time: '2026-12-10T11:00:00', end_time: '2026-12-29T14:00:00',
      pnl_snapshot: {
        method: 'ledger_true_pnl', profit_ratio: 0, total_pnl: 0,
        realized_pnl: 0, unrealized_pnl: 0, open_volume: 0,
        pnl_status: pending ? 'pending_external_reconciliation' : 'complete',
        external_exit_volume: pending ? 1200 : 0, is_degraded: pending,
      },
    }
  }

  it('待对账会话在桌面和移动布局明确提示未知收益', () => {
    useGridStore().sessions = [session(true)]
    const wrapper = mount(GridStatusPanel)
    expect(wrapper.text()).toContain('汇总盈亏（含待对账会话）')
    expect(wrapper.text()).toContain('外部清仓 · 盈亏待对账')
    const desktop = wrapper.find('tbody tr').findAll('td')
    expect(desktop[2].text()).toBe('待对账')
    expect(desktop[3].text()).toBe('待对账')
    expect(wrapper.find('article').text()).toContain('待对账')
    wrapper.unmount()
  })

  it('完整账本保留正常盈亏展示', () => {
    useGridStore().sessions = [session(false)]
    const wrapper = mount(GridStatusPanel)
    expect(wrapper.text()).not.toContain('待对账')
    expect(wrapper.text()).toContain('真实账本')
    wrapper.unmount()
  })

  it('打开历史详情显示外部退出批次和待对账收益', async () => {
    const store = useGridStore()
    store.sessions = [session(true)]
    store.ledgerBySession[7] = {
      session_id: 7,
      summary: { pnl_status: 'pending_external_reconciliation', true_pnl: 0, open_volume: 0 },
      lots: [{ id: 1, status: 'external_closed', original_volume: 1200,
               remaining_volume: 0, realized_volume: 0 }],
      matches: [], trades: [], totalCount: 1,
    } as any
    vi.spyOn(store, 'fetchLedger').mockResolvedValue(store.ledgerBySession[7])
    const wrapper = mount(GridStatusPanel, { global: { stubs: { teleport: true } } })
    const button = wrapper.findAll('button').find(el => el.text().includes('详情'))
    expect(button).toBeDefined()
    await button!.trigger('click')
    expect(wrapper.text()).toContain('外部退出')
    expect(wrapper.text()).toContain('待对账')
    expect(wrapper.text()).toContain('未平网格 0 股')
    wrapper.unmount()
  })
})
