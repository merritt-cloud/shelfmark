import { describe, expect, it } from 'vitest';

import { buildRowEntries, normalizeOrderedValue } from '../components/settings/fields/TableField';

describe('TableField row entries', () => {
  it('keeps keys stable when controlled row values are replaced', () => {
    const rowIds = ['row-0'];

    const [firstEntry] = buildRowEntries([{ url: 'https://example.com' }], rowIds);
    const [secondEntry] = buildRowEntries([{ url: 'https://example.com/changed' }], rowIds);

    expect(secondEntry.key).toBe(firstEntry.key);
  });

  it('keeps remaining row keys when a row is removed', () => {
    const rowIds = ['row-0', 'row-1'];

    const initialEntries = buildRowEntries(
      [{ url: 'https://one.test' }, { url: 'https://two.test' }],
      rowIds,
    );
    const remainingIds = rowIds.filter((_, index) => index !== 0);
    const [remainingEntry] = buildRowEntries([{ url: 'https://two.test' }], remainingIds);

    expect(initialEntries[0].key).not.toBe(initialEntries[1].key);
    expect(remainingEntry.key).toBe(initialEntries[1].key);
  });
});

describe('TableField ordered list column', () => {
  it('keeps the saved order', () => {
    expect(
      normalizeOrderedValue([
        { id: 'cbr', enabled: true },
        { id: 'cbz', enabled: true },
      ]),
    ).toEqual([
      { id: 'cbr', enabled: true },
      { id: 'cbz', enabled: true },
    ]);
  });

  it('keeps unticked items in place', () => {
    expect(
      normalizeOrderedValue([
        { id: 'pdf', enabled: false },
        { id: 'cbz', enabled: true },
      ]),
    ).toEqual([
      { id: 'pdf', enabled: false },
      { id: 'cbz', enabled: true },
    ]);
  });

  it('treats a missing enabled flag as off', () => {
    expect(normalizeOrderedValue([{ id: 'cbz' }])).toEqual([{ id: 'cbz', enabled: false }]);
  });

  it('drops entries that are not items and repeated ids', () => {
    expect(
      normalizeOrderedValue([
        'cbz',
        null,
        { id: 5 },
        { id: 'cbz', enabled: true },
        { id: 'cbz', enabled: false },
      ]),
    ).toEqual([{ id: 'cbz', enabled: true }]);
  });

  it.each([undefined, null, '', 'cbz', {}])('reads %p as an empty list', (value) => {
    expect(normalizeOrderedValue(value)).toEqual([]);
  });
});
