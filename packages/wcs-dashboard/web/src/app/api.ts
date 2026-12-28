import { I18n } from './i18n';
import { Injectable, inject, signal } from '@angular/core';

export interface Reply {
  exit_code: number;
  result: any;
}

@Injectable({ providedIn: 'root' })
export class Api {
  i18n = inject(I18n);
  last = signal<Reply | null>(null);
  message = signal<string | { key: string }>('');
  log = signal('');
  progress = signal<Record<string, any>>({});
  command = signal('');
  busy = signal(0);
  showLog = signal(false);

  async get(path: string): Promise<any> {
    const response = await fetch('/api/' + path);
    if (!response.ok) throw await this.responseError(response);
    return response.json();
  }
  async send(path: string, body: any, method = 'POST'): Promise<any> {
    const response = await fetch('/api/' + path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw await this.responseError(response);
    return response.json();
  }
  async action(pkg: string, argv: string[]): Promise<Reply> {
    this.command.set(
      'uv run ' +
        pkg +
        ' ' +
        argv
          .map((v) => (/^[\w./:-]+$/.test(v) ? v : "'" + v.replaceAll("'", "'\\''") + "'"))
          .join(' '),
    );
    this.last.set(null);
    this.log.set('');
    this.progress.set({});
    return this.watch(await this.send('actions', { package: pkg, argv }));
  }
  watch(operation: any): Promise<Reply> {
    this.busy.update((v) => v + 1);
    return new Promise((resolve, reject) => {
      const events = this.stream(operation.events_url, operation.source, (reply) => {
        this.last.set(reply);
        this.busy.update((v) => v - 1);
        resolve(reply);
      });
      events.onerror = async () => {
        // Recover observation only. Never replay the action POST.
        try {
          const state = await this.get('operations/' + operation.id);
          if (state.reply) {
            events.close();
            this.last.set(state.reply);
            this.busy.update((v) => v - 1);
            resolve(state.reply);
          } else if (state.state === 'unknown') {
            events.close();
            this.busy.update((v) => v - 1);
            reject({ messageKey: 'errors.observationInterrupted' });
          }
        } catch (error) {
          this.error(error);
        }
      };
    });
  }
  stream(url: string, terminalSource: string, done?: (reply: Reply) => void): EventSource {
    const source = new EventSource(url);
    const seen = new Set<string>();
    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      const key = event.source + ':' + event.id;
      if (seen.has(key)) return;
      seen.add(key);
      const data = event.data || {};
      if (event.type.endsWith('.log')) {
        // A viewport tail, not event retention: complete logs stay in files/Prefect.
        this.log.update((v) => (v + (data.text || '')).slice(-65536));
      }
      if (event.type.endsWith('.progress'))
        this.progress.update((v) => ({ ...v, [data.phase || event.subject]: data }));
      if (event.type === 'wcs.command.finished' && event.source === terminalSource) {
        source.close();
        done?.({ exit_code: data.exit_code, result: data.result });
      }
    };
    return source;
  }
  private async responseError(response: Response) {
    const text = await response.text();
    try {
      const value = JSON.parse(text);
      if (value.detail?.message_key) return { messageKey: value.detail.message_key };
    } catch {}
    return new Error(text);
  }
  notice() {
    const message = this.message();
    return typeof message === 'string' ? message : this.i18n.t(message.key);
  }
  error(error: any) {
    this.message.set(error?.messageKey ? { key: error.messageKey } : String(error));
  }
}
