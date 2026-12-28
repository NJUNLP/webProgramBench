import { Routes } from '@angular/router';
import { Overview } from './overview';
import { Resources } from './resources';
import { Experiments, CreateExperiment, Experiment } from './experiments';
import { Workflows, RunDetail, WorkflowWizard } from './workflows';

import { Tasks, CreateTask, TaskDetail } from './tasks';

export const routes: Routes = [
  { path: '', component: Overview },
  { path: 'resources', component: Resources },
  { path: 'tasks', component: Tasks },
  { path: 'tasks/new', component: CreateTask },
  { path: 'tasks/detail', component: TaskDetail },
  {
    path: 'tasks/inference',
    loadComponent: () => import('./inference').then((m) => m.Inference),
  },
  {
    path: 'tasks/judging',
    loadComponent: () => import('./judging').then((m) => m.Judging),
  },
  { path: 'tasks/workflows', component: Workflows, data: { context: 'task' } },
  { path: 'tasks/workflows/new', component: WorkflowWizard, data: { context: 'task' } },
  { path: 'tasks/workflows/runs/:id', component: RunDetail, data: { context: 'task' } },
  { path: 'experiments', component: Experiments },
  { path: 'experiments/new', component: CreateExperiment },
  { path: 'experiments/detail', component: Experiment },
  { path: 'experiments/workflows', component: Workflows },
  { path: 'experiments/workflows/new', component: WorkflowWizard },
  { path: 'experiments/workflows/runs/:id', component: RunDetail },
  { path: '**', redirectTo: '' },
];
