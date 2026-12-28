import { DOCUMENT } from '@angular/common';
import { Injectable, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { TranslateService } from '@ngx-translate/core';
import { firstValueFrom } from 'rxjs';

export const LANGUAGES = ['zh_CN', 'en_US'] as const;
export type Language = (typeof LANGUAGES)[number];

/** Browser presentation only; changing language never dispatches a WCS action. */
@Injectable({ providedIn: 'root' })
export class I18n {
  private translate = inject(TranslateService);
  private document = inject(DOCUMENT);
  private current = signal<Language>('zh_CN');
  readonly locale = this.current.asReadonly();
  readonly localeTag = computed(() => this.locale().replace('_', '-'));
  readonly languages = LANGUAGES;

  constructor() {
    this.translate.onLangChange.pipe(takeUntilDestroyed()).subscribe((event) => {
      this.current.set(event.lang as Language);
      this.document.documentElement.lang = this.localeTag();
      this.document.title = this.t('app.title');
      localStorage.setItem('wcs-language', event.lang);
    });
  }

  async initialize() {
    const saved = localStorage.getItem('wcs-language') as Language;
    await firstValueFrom(this.translate.setFallbackLang('zh_CN'));
    await this.use(LANGUAGES.includes(saved) ? saved : 'zh_CN');
  }

  async use(language: Language) {
    await firstValueFrom(this.translate.use(language));
  }

  t(key: string, params?: Record<string, unknown>): string {
    // Track the locale in zoneless components and computed presentation helpers.
    this.locale();
    return this.translate.instant(key, params);
  }
}
