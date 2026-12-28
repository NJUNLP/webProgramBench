// Execute next to the installed production dependencies, using Nest's own route scanner.
import 'reflect-metadata';
import { writeFileSync } from 'node:fs';
import { RequestMethod } from '@nestjs/common';
import { DECORATORS } from '@nestjs/swagger';
import { PATH_METADATA } from '@nestjs/common/constants.js';
import { MetadataScanner } from '@nestjs/core/metadata-scanner.js';
import { PathsExplorer } from '@nestjs/core/router/paths-explorer.js';
import { controllers } from './dist/controllers/index.js';
import { excludePaths } from './dist/constants.js';
import { MetadataKey } from './dist/enum.js';
const explorer = new PathsExplorer(new MetadataScanner());
const list = (x) => Array.isArray(x) ? x : [x];
const endpoints = [];
for (const controller of controllers) {
  for (const route of explorer.scanForPaths(Object.create(controller.prototype))) {
    for (const prefix of list(Reflect.getMetadata(PATH_METADATA, controller))) {
      for (const suffix of route.path) {
        const nativePath = ('/' + prefix + '/' + suffix).replace(/\/+/g, '/').replace(/\/$/, '') || '/';
        const path = excludePaths.includes(nativePath) ? nativePath : '/api' + nativePath;
        endpoints.push({path, methods: [RequestMethod[route.requestMethod]], controller: controller.name,
          schema_excluded: Reflect.getMetadata(DECORATORS.API_EXCLUDE_ENDPOINT, route.targetCallback)?.disable === true,
          action: route.methodName, native_path: nativePath, version: route.version ?? null,
          auth: Reflect.getMetadata(MetadataKey.AuthRoute, route.targetCallback) ?? null});
      }
    }
  }
}
endpoints.sort((a,b) => (a.path+a.methods).localeCompare(b.path+b.methods));
writeFileSync(process.argv[2], JSON.stringify({version:1, created:new Date().toISOString(), website:'immich', source:'NestJS PathsExplorer production controllers', endpoints}, null, 2)+'\n');
