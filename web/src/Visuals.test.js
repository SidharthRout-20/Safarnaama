import { describe, expect, it } from 'vitest'
import { commonsFile, lookUpPhoto } from './Visuals'

const reply = (body, ok = true) => Promise.resolve({ ok, json: () => Promise.resolve(body) })
const fake = (licence) => (url) =>
  url.includes('/rest_v1/')
    ? reply({ type: 'standard', title: 'Ubud', originalimage: { source: 'https://upload.wikimedia.org/wikipedia/commons/a/ab/Ubud_Palace.jpg' } })
    : reply({ query: { pages: { 1: { imageinfo: [{ thumburl: 'https://upload.wikimedia.org/x/1280px-Ubud_Palace.jpg', descriptionurl: 'https://commons.wikimedia.org/wiki/File:Ubud_Palace.jpg', extmetadata: { LicenseShortName: { value: licence }, Artist: { value: '<a href="#">Jane Doe</a>' } } }] } } } })

describe('photos for places outside the bundled set', () => {
  it('uses a freely licensed Wikipedia lead image, with its credit', async () => {
    const p = await lookUpPhoto('Ubud', fake('CC BY-SA 4.0'))
    expect(p).toEqual({ src: 'https://upload.wikimedia.org/x/1280px-Ubud_Palace.jpg', landmark: 'Ubud', author: 'Jane Doe', license: 'CC BY-SA 4.0', source: 'https://commons.wikimedia.org/wiki/File:Ubud_Palace.jpg' })
  })
  it('shows nothing for an image that is not under a free licence', async () => {
    expect(await lookUpPhoto('Uluwatu', fake('Fair use'))).toBeNull()
  })
  it('finds the file behind a thumbnail URL', () => {
    expect(commonsFile('https://thumb.wikimedia.org/wikipedia/commons/thumb/5/5d/Ubud_%2849818456887%29.jpg/3840px-Ubud_%2849818456887%29.jpg?utm_source=x')).toBe('File:Ubud_(49818456887).jpg')
    expect(commonsFile('https://upload.wikimedia.org/wikipedia/commons/a/ab/Ubud_Palace.jpg')).toBe('File:Ubud_Palace.jpg')
  })
  it('shows nothing when the lookup fails', async () => {
    expect(await lookUpPhoto('Nowhere', () => Promise.reject(new Error('offline')))).toBeNull()
  })
})
