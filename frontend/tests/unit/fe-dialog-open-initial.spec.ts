/**
 * 回归：`open` 初始即为 `true` 时，`<dialog>` 必须真的 `showModal()`。
 *
 * ## 这个 bug 为什么能藏很久
 *
 * `Dialog.vue` 原本只靠 `watch(() => props.open, fn, { immediate: true })`。
 * `immediate` 的回调在 **`setup()` 阶段同步执行**，此时模板尚未挂载，
 * `dialogRef.value === null`，回调里的 `if (!el) return` 直接退出。
 *
 * 如果组件**初始** `open=true`（`SettingsHostPage` 就是 `const open = ref(true)`），
 * `props.open` 之后再也不变化 → watcher 永不重入 → `showModal()` 一次都不调用
 * → 原生 `<dialog>` 保持关闭 → 整页白壳。
 *
 * ## 为什么现有测试没抓到
 *
 * `fe07a-settings.spec.ts` 的 `beforeAll` 里补了 `showModal` 的桩实现，但
 * **没有任何断言检查它被调用过**。桩让「不崩」成立，「真的打开了吗」没人问。
 * 一个只保证不抛错的桩，会掩盖它本该暴露的缺陷。
 *
 * 所以这里不看 UI 文本，只数调用次数——这是唯一能证明「弹层真的弹出来了」
 * 的证据。断言必须能区分两种实现：删掉 `onMounted` 补丁后本用例必须红。
 */

import { beforeAll, beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'

import Dialog from '@/shared/ui/Dialog/Dialog.vue'

/** `showModal` 的调用记录：跨用例重置，避免互相污染。 */
const showModalCalls: string[] = []
const closeCalls: string[] = []

beforeAll(() => {
  const proto = window.HTMLDialogElement.prototype
  // 无条件覆盖成可观测的桩（不是「缺了才补」）——否则无法统计调用
  proto.showModal = function showModal(this: HTMLDialogElement) {
    showModalCalls.push('showModal')
    this.setAttribute('open', '')
  }
  proto.close = function close(this: HTMLDialogElement) {
    closeCalls.push('close')
    this.removeAttribute('open')
  }
})

beforeEach(() => {
  showModalCalls.length = 0
  closeCalls.length = 0
})

/** 承载被侧组件的最小外壳：`ref(true)` 模拟「挂载即打开」。 */
const Host = defineComponent({
  props: { initial: { type: Boolean, default: true } },
  setup(props) {
    const open = ref(props.initial)
    return { open }
  },
  render() {
    return h(Dialog, { open: this.open, title: '测试弹层' }, () => 'inside')
  },
})

describe('Dialog 初始 open=true 必须真正 showModal', () => {
  it('挂载后立刻 showModal 一次（删掉 onMounted 补丁则此条必红）', () => {
    mount(Host, { props: { initial: true } })

    // 关键断言：不是「没报错」，而是「真的调了」
    expect(showModalCalls).toHaveLength(1)
  })

  it('初始 open=false 不调用 showModal', () => {
    mount(Host, { props: { initial: false } })

    expect(showModalCalls).toHaveLength(0)
  })

  it('open 由 false 变 true 时再次 showModal（watcher 路径未被补丁破坏）', async () => {
    const wrapper = mount(Host, { props: { initial: false } })
    expect(showModalCalls).toHaveLength(0)

    await wrapper.setProps({ initial: true })
    await wrapper.vm.$nextTick()

    // setProps 改的是 Host 的 props.initial，内部 ref 不跟随；
    // 这里直接驱动 Dialog 自身，验证 watch 分支仍然有效
    const direct = mount(Dialog, { props: { open: false, title: 't' } })
    expect(showModalCalls).toHaveLength(0)
    await direct.setProps({ open: true })
    await direct.vm.$nextTick()
    expect(showModalCalls).toHaveLength(1)
  })

  it('初始 open=true 且随后关闭 → close 被调用', async () => {
    const wrapper = mount(Dialog, { props: { open: true, title: 't' } })
    expect(showModalCalls).toHaveLength(1)

    await wrapper.setProps({ open: false })
    await wrapper.vm.$nextTick()

    expect(closeCalls).toHaveLength(1)
  })
})
