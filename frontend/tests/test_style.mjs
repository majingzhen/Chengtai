import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { test } from 'node:test'

const source = new URL('../src/', import.meta.url)
const read = (name) => readFileSync(new URL(name, source), 'utf8')
const css = read('style.css')
const colors = [...read('../../docs/palette.md').matchAll(/^\| `(--[\w-]+)` \| `(#[A-F0-9]{6})` \| `(#[A-F0-9]{6})`/gm)]

test('来源专属名称从清单读取', () => {
  for (const file of readdirSync(source).filter(name => /\.(svelte|ts)$/.test(name))) {
    assert.equal(/mail|imap|pop3|smtp|邮件|邮箱/i.test(read(file)), false, file)
  }
})

function luminance(color) {
  const [r, g, b] = color.slice(1).match(/../g).map((hex) => {
    const c = Number.parseInt(hex, 16) / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function palettes() {
  const themes = [css.match(/:root\s*{([^}]+)}/)?.[1], css.match(/:root\[data-theme=['"]dark['"]\]\s*{([^}]+)}/)?.[1]]
  return themes.map((theme, index) => {
    return Object.fromEntries(colors.map((row) => {
      const value = theme?.match(new RegExp(row[1] + ':\\s*(#[a-fA-F0-9]+);'))?.[1]?.toUpperCase()
      assert.equal(value, row[index + 2], row[1])
      return [row[1], value]
    }))
  })
}

test('浅色和深色采用 UI 颜色表，正文、链接、选中行和主按钮对比度达标', () => {
  assert.equal(colors.length, 24)
  for (const palette of palettes()) {
    for (const [foreground, background] of [
      ['#FFFFFF', '--accent'], ['#FFFFFF', '--accent-hover'], ['--link', '--bg'],
      ['--text-2', '--bg'], ['--text-2', '--bg-selected'], ['--text-2', '--bg-hover'],
    ]) {
      const first = luminance(palette[foreground] ?? foreground)
      const second = luminance(palette[background])
      assert.ok((Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05) >= 4.5, background)
    }
  }
})

test('深浅色的六组状态可区分，普通、悬停和选中行的状态文字对比度至少为 4.5', () => {
  const tones = ['bad', 'attn', 'active', 'wait', 'ok', 'idle']
  for (const palette of palettes()) {
    const labels = tones.map((tone) => palette['--status-' + tone])
    const dots = tones.map((tone) => palette['--dot-' + tone])
    assert.equal(new Set(labels).size, 6)
    assert.equal(new Set(dots).size, 6)
    for (const label of labels) {
      for (const background of ['--bg', '--bg-hover', '--bg-selected']) {
        const first = luminance(label)
        const second = luminance(palette[background])
        const ratio = (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05)
        assert.ok(ratio >= 4.5, label + ' 在 ' + background + ' 上的对比度为 ' + ratio)
      }
    }
  }
})

test('间距、字阶、圆角和动效按 UI 取值，样式声明不散落硬编码', () => {
  for (const [i, value] of [4, 8, 12, 16, 24, 32, 48].entries()) {
    assert.ok(css.includes('--sp-' + (i + 1) + ': ' + value + 'px;'))
  }
  const sizes = { xs: 14, sm: 15, base: 16, md: 18, lg: 22, xl: 28 }
  for (const [name, size] of Object.entries(sizes)) assert.ok(css.includes('--fs-' + name + ': ' + size + 'px;'))
  const components = readdirSync(source).filter((name) => name.endsWith('.svelte')).map(read)
  const styles = components.flatMap((file) => [...file.matchAll(/<style[^>]*>([^]*?)<\/style>/g)].map((m) => m[1]))
  for (const rules of [css.replace(/--[\w-]+\s*:[^;]+;/g, ''), ...styles]) {
    assert.doesNotMatch(rules, /#[a-f\d]{3,8}\b|\b(?:white|black|rgba?|hsla?)\b(?!-)|\d+m?s\b/i)
    assert.doesNotMatch(rules, /(?:padding|margin|gap|font-size|border-radius|box-shadow)[\w-]*\s*:[^;{}]*\d(?:px|rem|em)/)
  }
  assert.match(css, /prefers-reduced-motion:\s*reduce/)
})
