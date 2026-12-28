import { I18n } from './i18n';
import { Component, inject, signal } from '@angular/core';
import { RouterOutlet, RouterLink, RouterLinkActive } from '@angular/router';
import { Api } from './api';
import { UI, ResultView } from './shared';
import { MatIcon } from '@angular/material/icon';
import { MatMenuModule } from '@angular/material/menu';

@Component({
  imports: [...UI, RouterOutlet, RouterLink, RouterLinkActive, ResultView, MatIcon, MatMenuModule],
  selector: 'app-root',
  styleUrl: './app.scss',
  templateUrl: './app.html',
})
export class App {
  i18n = inject(I18n);
  api = inject(Api);
  context = signal<any>(null);
  theme = signal(localStorage.getItem('wcs-theme') || 'system');
  consoleOpen = this.api.showLog;
  follow = signal(true);
  logQuery = '';
  nav = [
    { path: '/', label: 'nav.overview', icon: 'home' },
    { path: '/resources', label: 'nav.resources', icon: 'dns' },
    { path: '/tasks', label: 'nav.tasks', icon: 'assignment' },
    { path: '/experiments', label: 'nav.experiments', icon: 'science' },
  ];
  constructor() {
    this.applyTheme();
    this.api.get('context').then((v) => this.context.set(v));
    this.api.get('operations').then((items) => {
      const active = items.filter((item: any) => item.state === 'running').at(-1);
      if (active) {
        this.api.command.set(active.source);
        this.api.watch(active).catch((error) => this.api.error(error));
      }
    });
  }
  toggleTheme() {
    this.theme.set(
      this.theme() === 'dark' ? 'light' : this.theme() === 'light' ? 'system' : 'dark',
    );
    localStorage.setItem('wcs-theme', this.theme());
    this.applyTheme();
  }
  applyTheme() {
    document.documentElement.style.colorScheme =
      this.theme() === 'system' ? 'light dark' : this.theme();
  }
  visibleLog() {
    return this.logQuery
      ? this.api
          .log()
          .split('\n')
          .filter((line) => line.includes(this.logQuery))
          .join('\n')
      : this.api.log();
  }
}
