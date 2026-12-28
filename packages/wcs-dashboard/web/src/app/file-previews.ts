import {
  AfterViewInit,
  Component,
  ElementRef,
  EventEmitter,
  Input,
  OnChanges,
  OnDestroy,
  Output,
  ViewChild,
  inject,
  signal,
} from '@angular/core';
import { EditorState, StateEffect } from '@codemirror/state';
import { EditorView, highlightSpecialChars, lineNumbers } from '@codemirror/view';
import { LanguageDescription, syntaxHighlighting } from '@codemirror/language';
import { languages } from '@codemirror/language-data';
import { classHighlighter } from '@lezer/highlight';
import { MarkdownComponent, MarkdownService, provideMarkdown } from 'ngx-markdown';
import { MatButtonModule } from '@angular/material/button';
import { TranslatePipe } from '@ngx-translate/core';

/** A read-only, viewport-rendered source viewer; grammars load on demand. */
@Component({
  selector: 'wcs-source-preview',
  template: '<div #editor class="source-editor"></div>',
  styles: ':host,.source-editor{display:block;height:100%;min-height:0;min-width:0}',
})
export class SourcePreview implements AfterViewInit, OnChanges, OnDestroy {
  @Input() content = '';
  @Input() path = '';
  @Input() label = '';
  @Input() follow = false;
  @ViewChild('editor', { static: true }) element!: ElementRef<HTMLElement>;
  private view?: EditorView;
  private revision = 0;
  private loadedPath?: string;
  ngAfterViewInit() {
    this.view = new EditorView({ parent: this.element.nativeElement });
    this.update();
  }
  ngOnChanges() {
    if (this.view) this.update();
  }
  private async update() {
    const view = this.view!;
    if (this.loadedPath === this.path) {
      const before = view.state.doc.toString();
      if (before !== this.content) view.dispatch({ changes: this.content.startsWith(before)
        ? { from: before.length, insert: this.content.slice(before.length) }
        : { from: 0, to: before.length, insert: this.content } });
      if (this.follow) view.dispatch({ effects: EditorView.scrollIntoView(view.state.doc.length) });
      return;
    }
    const revision = ++this.revision;
    this.loadedPath = this.path;
    view.setState(
      EditorState.create({
        doc: this.content,
        extensions: [
          EditorState.readOnly.of(true),
          EditorView.editable.of(false),
          EditorView.contentAttributes.of({ tabindex: '0', 'aria-label': this.label }),
          lineNumbers(),
          highlightSpecialChars(),
          syntaxHighlighting(classHighlighter),
          EditorView.theme({
            '&': {
              height: '100%',
              backgroundColor: 'var(--mat-sys-surface)',
              color: 'var(--mat-sys-on-surface)',
            },
            '.cm-scroller': {
              overflow: 'auto',
              fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace',
              fontSize: '13px',
              lineHeight: '1.65',
            },
            '.cm-content': { padding: '12px 0' },
            '.cm-line': { padding: '0 12px' },
            '.cm-gutters': {
              backgroundColor: 'var(--mat-sys-surface-container-low)',
              color: 'var(--mat-sys-on-surface-variant)',
              borderColor: 'var(--mat-sys-outline-variant)',
            },
            '&.cm-focused': { outline: 'none' },
            '.cm-content:focus-visible': {
              outline: '2px solid var(--mat-sys-primary)',
              outlineOffset: '-2px',
            },
          }),
        ],
      }),
    );
    const description = LanguageDescription.matchFilename(
      languages,
      this.path.split('/').pop() || '',
    );
    if (description) {
      const support = await description.load();
      if (this.view === view && this.revision === revision)
        view.dispatch({ effects: StateEffect.appendConfig.of(support) });
    }
  }
  ngOnDestroy() {
    this.view?.destroy();
    this.view = undefined;
    this.revision++;
  }
}

/** ngx-markdown retains Angular's sanitization; relative artifacts stay in this browser. */
@Component({
  selector: 'wcs-markdown-preview',
  imports: [MarkdownComponent],
  providers: [provideMarkdown()],
  template: '<markdown [data]="content" (ready)="resolveLinks()" (click)="follow($event)" />',
})
export class MarkdownPreview {
  @Input() content = '';
  @Input() path = '';
  @Input() query = '';
  @Output() openFile = new EventEmitter<{ path: string; directory: boolean }>();
  private element = inject<ElementRef<HTMLElement>>(ElementRef);
  constructor() {
    // Resolve Markdown URLs before insertion, so images never request an SPA-relative URL.
    inject(MarkdownService).options = {
      walkTokens: (token) => {
        if (token.type === 'image' || token.type === 'link') {
          const path = this.local(token.href);
          if (path)
            token.href =
              this.artifactUrl(path) +
              (token.type === 'link' && token.href.endsWith('/') ? '&is_directory=true' : '');
        }
      },
    };
  }
  private artifactUrl(path: string) { return '/api/artifact?path=' + encodeURIComponent(path) + (this.query ? '&' + this.query : ''); }
  private local(value: string) {
    if (!value || value.startsWith('/api/artifact?') || /^(?:[a-z][\w+.-]*:|\/\/|#)/i.test(value))
      return null;
    return decodeURIComponent(new URL(value, 'file://' + this.path).pathname);
  }
  resolveLinks() {
    for (const node of this.element.nativeElement.querySelectorAll<HTMLImageElement>('img[src]')) {
      const path = this.local(node.getAttribute('src') || '');
      if (path) node.src = this.artifactUrl(path);
    }
    for (const node of this.element.nativeElement.querySelectorAll<HTMLAnchorElement>('a[href]')) {
      const href = node.getAttribute('href') || '',
        url = href.startsWith('/api/artifact?') ? new URL(href, location.origin) : null,
        path = url?.searchParams.get('path') || this.local(href);
      if (path) {
        node.dataset['filePath'] = path;
        node.dataset['directory'] = String(
          url?.searchParams.get('is_directory') === 'true' || href.endsWith('/'),
        );
        node.href = this.artifactUrl(path);
      } else if (!href.startsWith('#')) {
        node.target = '_blank';
        node.rel = 'noopener noreferrer';
      }
    }
  }
  follow(event: MouseEvent) {
    const anchor = (event.target as HTMLElement).closest<HTMLAnchorElement>('a');
    if (
      anchor?.dataset['filePath'] &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.shiftKey &&
      event.button === 0
    ) {
      event.preventDefault();
      this.openFile.emit({
        path: anchor.dataset['filePath'],
        directory: anchor.dataset['directory'] === 'true',
      });
    }
  }
}

@Component({
  selector: 'wcs-image-preview',
  imports: [MatButtonModule, TranslatePipe],
  template: ` <div class="image-controls segmented">
      <button
        mat-button
        [class.selected]="fit()"
        [attr.aria-pressed]="fit()"
        (click)="fit.set(true)"
      >
        {{ 'files.fitImage' | translate }}
      </button>
      <button
        mat-button
        [class.selected]="!fit()"
        [attr.aria-pressed]="!fit()"
        (click)="fit.set(false)"
      >
        {{ 'files.actualImage' | translate }}
      </button>
    </div>
    <div class="image-stage" [class.fit]="fit()">
      @if (failed()) {
        <p>{{ 'files.imageFailed' | translate }}</p>
      }
      <img
        [hidden]="failed()"
        [src]="url || '/api/artifact?path=' + encodeURIComponent(path)"
        [alt]="name"
        decoding="async"
        (error)="failed.set(true)"
      />
    </div>`,
})
export class ImagePreview implements OnChanges {
  @Input() path = '';
  @Input() url = '';
  @Input() name = '';
  fit = signal(true);
  failed = signal(false);
  encodeURIComponent = encodeURIComponent;
  ngOnChanges() {
    this.fit.set(true);
    this.failed.set(false);
  }
}
