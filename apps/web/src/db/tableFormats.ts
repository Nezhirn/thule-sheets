import type { IStyleData } from '@univerjs/core';

export type CellStyles = Record<string, IStyleData>;

/** Display preferences for one user and table. Store styles under hashed row keys. */
export class TableFormats {
  private readonly rows = new Map<string, CellStyles>();
  private readonly hashes = new Map<string, string>();
  private readonly saved: Map<string, CellStyles>;
  private readonly pending = new Map<string, CellStyles | undefined>();
  private timer: number | undefined;

  constructor(private readonly storageKey: string) {
    this.saved = this.read();
  }

  private read(): Map<string, CellStyles> {
    try {
      const entries = localStorage.getItem(this.storageKey);
      if (entries) return new Map(JSON.parse(entries) as Array<[string, CellStyles]>);
    } catch {
      // Formatting can still be used with browser storage disabled.
    }
    return new Map();
  }

  get(key: string): CellStyles | undefined {
    return this.rows.get(key);
  }

  async load(keys: string[]): Promise<void> {
    if (!this.saved.size || !crypto.subtle) return;
    await Promise.all(keys.map(async (key) => {
      if (this.hashes.has(key)) return;
      const hash = await this.hash(key);
      if (this.hashes.has(key)) return;
      this.hashes.set(key, hash);
      const style = this.saved.get(hash);
      if (style && !this.rows.has(key)) this.rows.set(key, style);
    }));
  }

  set(key: string, value: CellStyles | undefined): void {
    if (value) this.rows.set(key, value);
    else this.rows.delete(key);
    if (crypto.subtle) void this.persist(key).catch(() => undefined);
  }

  private async hash(key: string): Promise<string> {
    const bytes = new TextEncoder().encode(`${this.storageKey}\0${key}`);
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
    return Array.from(digest, (byte) => byte.toString(16).padStart(2, '0')).join('');
  }

  private async persist(key: string): Promise<void> {
    const hash = this.hashes.get(key) ?? await this.hash(key);
    this.hashes.set(key, hash);
    const style = this.rows.get(key);
    if (style) this.saved.set(hash, style);
    else this.saved.delete(hash);
    this.pending.set(hash, style);
    this.timer ??= window.setTimeout(() => this.flush(), 0);
  }

  private flush(): void {
    this.timer = undefined;
    try {
      const current = this.read();
      for (const [hash, style] of this.pending) {
        if (style) current.set(hash, style);
        else current.delete(hash);
      }
      localStorage.setItem(this.storageKey, JSON.stringify([...current]));
    } catch {
      // The current view keeps its formats if browser storage is full or unavailable.
    } finally {
      this.pending.clear();
    }
  }
}
