import { I18n } from './i18n';
import { CommonModule } from '@angular/common';
import {
  Component,
  ElementRef,
  EventEmitter,
  Input,
  Output,
  ViewChild,
  inject,
  signal,
  OnChanges,
  OnDestroy,
  SimpleChanges,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { DomSanitizer } from '@angular/platform-browser';
import { MatButtonModule } from '@angular/material/button';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatSelectModule } from '@angular/material/select';
import { MatProgressBarModule } from '@angular/material/progress-bar';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { TranslatePipe } from '@ngx-translate/core';
import { Api, Reply } from './api';
import { MatIcon } from '@angular/material/icon';
import { SourcePreview, MarkdownPreview, ImagePreview } from './file-previews';

export const UI = [
  CommonModule,
  FormsModule,
  MatButtonModule,
  MatFormFieldModule,
  MatInputModule,
  MatSelectModule,
  MatProgressBarModule,
  MatCheckboxModule,
  TranslatePipe,
];

@Component({
  selector: 'wcs-result',
  imports: [...UI],
  template: `
    @if (value) {
      <div class="result" [class.failure]="value.exit_code !== 0">
        <span class="badge">{{
          value.exit_code === 0
            ? value.result.status === 'partial'
              ? ('common.waitingResources' | translate)
              : ('common.done' | translate)
            : value.result.status === 'conflict'
              ? ('common.conflict' | translate)
              : ('common.failed' | translate)
        }}</span>
        @for (error of value.result.errors || []; track $index) {
          <p class="error">{{ message(error) }}</p>
        }
        @for (warning of value.result.warnings || []; track $index) {
          <p class="warning">{{ warning.code }}: {{ warning.message }}</p>
        }
      </div>
    }
  `,
})
export class ResultView {
  i18n = inject(I18n);
  @Input() value: Reply | null = null;
  @Input() expanded = false;
  message(e: any) {
    return e.message_key
      ? this.i18n.t(e.message_key)
      : e.code === 'destination_exists'
        ? this.i18n.t('errors.destinationExists')
        : e.message;
  }
}

@Component({
  selector: 'wcs-action',
  imports: [...UI],
  template: `
    <button mat-flat-button [disabled]="pending() || disabled" (click)="run()">
      {{ pending() ? ('common.workingEllipsis' | translate) : label }}
    </button>
  `,
})
export class Action {
  api = inject(Api);
  pending = signal(false);
  @Input() package = 'wcs-exp';
  @Input() argv: string[] = [];
  @Input() label = '';
  @Input() disabled = false;
  @Output() completed = new EventEmitter<Reply>();
  async run() {
    this.pending.set(true);
    try {
      this.completed.emit(await this.api.action(this.package, this.argv));
    } catch (error) {
      this.api.error(error);
    } finally {
      this.pending.set(false);
    }
  }
}

@Component({
  selector: 'wcs-files',
  imports: [...UI, MatIcon, SourcePreview, MarkdownPreview, ImagePreview],
  templateUrl: './files.html',
})
export class Files implements OnChanges, OnDestroy {
  api = inject(Api);
  i18n = inject(I18n);
  sanitizer = inject(DomSanitizer);
  @Input() directory = '';
  @Input() active = true;
  @Input() containers = true;
  @ViewChild('fileList') fileList?: ElementRef<HTMLElement>;
  path = '.';
  query = '';
  raw = false;
  rootDirectory = signal('');
  currentDirectory = signal('');
  entries = signal<any[]>([]);
  selected = signal('');
  original = signal('');
  content = signal('');
  next = signal(0);
  size = signal(0);
  preview = signal(false);
  viewing = signal(false);
  loading = signal(false);
  source = '';
  sources = signal<string[]>([]);
  following = signal(false);
  private subscription?: EventSource;
  private decoder = new TextDecoder();
  private directoryRequest = 0;
  private fileRequest = 0;
  filteredEntries() {
    return this.entries().filter((e: any) =>
      e.name.toLowerCase().includes(this.query.toLowerCase()),
    );
  }
  breadcrumbs() {
    const root = this.rootDirectory(),
      current = this.currentDirectory();
    if (!root) return [];
    const relative = current === root ? '' : current.slice(root === '/' ? 1 : root.length + 1);
    const result = [{ name: this.basename(root), path: root }];
    for (const name of relative.split('/').filter(Boolean))
      result.push({ name, path: (result[result.length - 1].path === '/' ? '' : result[result.length - 1].path) + '/' + name });
    return result;
  }
  ngOnChanges(changes: SimpleChanges) {
    if (!this.active) this.stopFollow();
    if (this.directory && changes['directory']) {
      this.source = '';
      this.rootDirectory.set('');
      this.navigate('.');
      this.loadSources();
    } else if (this.active && changes['active']) {
      this.loadSources();
    }
  }
  ngOnDestroy() { this.stopFollow(); }
  async loadSources() {
    if (!this.containers) { this.sources.set([]); return false; }
    const directory = this.directory;
    try {
      const reply = await this.api.get('experiments/status?directory=' + encodeURIComponent(directory));
      if (directory === this.directory) {
        const values = (reply.result?.data?.projects || []).flatMap((p: any) =>
          (p.services || []).filter((s: any) => s.container_id).map((s: any) => p.group + '/' + s.service));
        this.sources.set(values);
        if (this.source && !values.includes(this.source)) {
          this.source = ''; this.changeSource(); return true;
        }
      }
    } catch { this.sources.set([]); }
    return false;
  }
  async refresh() { if (!(await this.loadSources())) await this.load(); }
  changeSource() {
    this.rootDirectory.set('');
    this.navigate(this.source ? '/' : '.');
  }
  sourceQuery() {
    return this.source ? 'directory=' + encodeURIComponent(this.directory) + '&service=' + encodeURIComponent(this.source) : '';
  }
  artifactUrl(path: string) { return '/api/artifact?path=' + encodeURIComponent(path) + (this.source ? '&' + this.sourceQuery() : ''); }
  stopFollow() { this.subscription?.close(); this.subscription = undefined; this.following.set(false); }
  toggleFollow() {
    if (this.following()) { this.stopFollow(); return; }
    this.fileRequest++;
    this.original.set(''); this.content.set(''); this.loading.set(false);
    this.decoder = new TextDecoder();
    const subscription = new EventSource('/api/files/follow?' + this.sourceQuery() + '&path=' + encodeURIComponent(this.selected()));
    this.subscription = subscription; this.following.set(true);
    subscription.onmessage = message => {
      if (this.subscription !== subscription) return;
      const event = JSON.parse(message.data), value = event.data;
      if (event.type === 'wcs.command.finished') {
        this.stopFollow();
        if (value.exit_code) this.api.error(value.result.errors?.[0]?.message || this.i18n.t('files.unavailable'));
      } else if (event.type === 'wcs.command.progress') {
        if (value.reset) { this.original.set(''); this.decoder = new TextDecoder(); }
        const text = this.original() + this.decode(value);
        this.original.set(text); this.content.set(text);
        this.next.set(value.next_offset); this.size.set(value.size);
      }
    };
    subscription.onerror = () => { if (this.subscription === subscription) this.stopFollow(); };
  }
  private decode(value: any) {
    if (!value.encoding) return value.content;
    const bytes = value.encoding === 'base64' ? Uint8Array.from(atob(value.content), c => c.charCodeAt(0)) : new TextEncoder().encode(value.content);
    return this.decoder.decode(bytes, { stream: true });
  }
  basename(value: string) {
    return value.split('/').pop() || value;
  }
  navigate(path: string) {
    this.stopFollow();
    this.path = path;
    this.query = '';
    this.selected.set('');
    this.viewing.set(false);
    this.fileRequest++;
    if (this.fileList) this.fileList.nativeElement.scrollTop = 0;
    return this.load();
  }
  up() {
    const parent = this.currentDirectory().substring(0, this.currentDirectory().lastIndexOf('/'));
    return this.navigate(this.source ? parent || '/' : parent === this.rootDirectory() ? '.' : parent || '.');
  }
  async load() {
    const request = ++this.directoryRequest;
    try {
      const result = await this.api.get(
        'files?directory=' +
          encodeURIComponent(this.directory) +
          '&path=' +
          encodeURIComponent(this.path) + (this.source ? '&service=' + encodeURIComponent(this.source) : ''),
      );
      if (request !== this.directoryRequest) return;
      // Docker/host paths come from the API; the experiment remains the navigation root.
      const folder = result.directory || (this.path === '.' ? this.directory : this.path);
      if (!this.rootDirectory()) this.rootDirectory.set(folder);
      this.currentDirectory.set(folder);
      this.entries.set(result.entries);
    } catch (error) {
      if (request === this.directoryRequest) this.api.error(error);
    }
  }
  kind() {
    const path = this.selected();
    if (/\.(?:avif|bmp|gif|ico|jpe?g|png|svg|webp)$/i.test(path)) return 'image';
    if (/\.(?:md|markdown)$/i.test(path)) return 'markdown';
    if (/\.html?$/i.test(path)) return 'html';
    return 'source';
  }
  async open(entry: any) {
    if (entry.directory) return this.navigate(entry.path);
    this.stopFollow();
    this.decoder = new TextDecoder();
    this.fileRequest++;
    this.selected.set(entry.path);
    this.original.set('');
    this.content.set('');
    this.raw = false;
    this.preview.set(this.kind() === 'markdown');
    this.next.set(0);
    this.size.set(0);
    this.viewing.set(true);
    this.loading.set(false);
    if (this.kind() !== 'image') return this.more();
  }
  async openLinked(entry: { path: string; directory: boolean }) {
    if (entry.directory) return this.navigate(entry.path);
    const parent = entry.path.substring(0, entry.path.lastIndexOf('/'));
    if (parent !== this.currentDirectory()) await this.navigate(parent);
    return this.open(entry);
  }
  async more() {
    const path = this.selected(),
      offset = this.next(),
      request = this.fileRequest;
    this.loading.set(true);
    try {
      const result = await this.api.get(
        'text?path=' + encodeURIComponent(path) + '&offset=' + offset + (this.source ? '&' + this.sourceQuery() : ''),
      );
      if (request !== this.fileRequest || path !== this.selected()) return;
      const original = (offset ? this.original() : '') + this.decode(result);
      this.original.set(original);
      let text = original;
      if (result.next_offset === result.size) {
        try {
          text = JSON.stringify(JSON.parse(original), null, 2);
        } catch {}
      }
      this.content.set(text);
      this.next.set(result.next_offset);
      this.size.set(result.size);
    } catch (error) {
      if (request === this.fileRequest) this.api.error(error);
    } finally {
      if (request === this.fileRequest) this.loading.set(false);
    }
  }
  download() {
    return '/api/download?path=' + encodeURIComponent(this.selected()) + (this.source ? '&' + this.sourceQuery() : '');
  }
  safeUrl() {
    return this.sanitizer.bypassSecurityTrustResourceUrl(
      this.artifactUrl(this.selected()),
    );
  }
}
