import { describe, expect, it } from 'vitest'
import { parseEmrId, parseEmrIds } from './emrIdParser'

describe('parseEmrId', () => {
  it('accepts a valid case_id', () => {
    const r = parseEmrId('DA1234567890')
    expect(r.type).toBe('case_id')
    expect(r.id).toBe('DA1234567890')
    expect(r.isValid).toBe(true)
  })

  it('accepts a valid admission_id', () => {
    const r = parseEmrId('ZY20250001')
    expect(r.type).toBe('admission_id')
    expect(r.isValid).toBe(true)
  })

  it('accepts a valid consent_id', () => {
    const r = parseEmrId('SQ00012345')
    expect(r.type).toBe('consent_id')
    expect(r.isValid).toBe(true)
  })

  it('accepts a valid staff_id', () => {
    const r = parseEmrId('D10023')
    expect(r.type).toBe('staff_id')
    expect(r.isValid).toBe(true)
  })

  it('rejects an invalid id', () => {
    const r = parseEmrId('abc')
    expect(r.type).toBe('unknown')
    expect(r.isValid).toBe(false)
  })

  it('rejects empty string', () => {
    const r = parseEmrId('')
    expect(r.type).toBe('unknown')
    expect(r.isValid).toBe(false)
  })

  it('trims whitespace before matching', () => {
    const r = parseEmrId('  DA1234567890  ')
    expect(r.type).toBe('case_id')
    expect(r.isValid).toBe(true)
  })
})

describe('parseEmrIds (batch)', () => {
  it('splits on whitespace and commas', () => {
    const out = parseEmrIds('DA1234567890 ZY20250001,abc\nSQ00012345;')
    expect(out.map((o) => `${o.type}:${o.isValid ? 'ok' : 'bad'}`)).toEqual([
      'case_id:ok',
      'admission_id:ok',
      'unknown:bad',
      'consent_id:ok',
    ])
  })
})