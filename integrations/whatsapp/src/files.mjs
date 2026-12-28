import { join } from 'node:path';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';

// Received files wait here until the gateway takes them.
export const mediaFiles = directory => ({
  save: async (data, metadata) => {
    const folder = join(directory, 'media');
    const path = join(folder, metadata.fileName.replace(/[^A-Za-z0-9_.-]/g, '_') + '-' + Date.now());
    await mkdir(folder, { recursive: true, mode: 0o700 });
    await writeFile(path, data, { mode: 0o600 });
    return { ...metadata, path };
  },
  // Read once: a failed request is never repeated, and the gateway keeps its own copy.
  read: async path => {
    const data = await readFile(path);
    await rm(path, { force: true });
    return data;
  },
});
