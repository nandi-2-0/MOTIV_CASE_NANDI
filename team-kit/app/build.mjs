import { cp } from 'node:fs/promises';
import { build, context } from 'esbuild';

const serve = process.argv.includes('--serve');
const options = {
  entryPoints: ['src/index.jsx'],
  outfile: 'build/app.js',
  bundle: true,
  minify: !serve,
  target: ['chrome90', 'safari15', 'firefox90'],
  define: {
    'process.env.NODE_ENV': JSON.stringify(serve ? 'development' : 'production'),
    'process.env.PUBLIC_URL': JSON.stringify(process.env.PUBLIC_URL ?? '.'),
    'process.env.REACT_APP_STAND_URL': JSON.stringify(process.env.REACT_APP_STAND_URL) ?? 'undefined',
    'process.env.REACT_APP_AGENT_URL': JSON.stringify(process.env.REACT_APP_AGENT_URL ?? ''),
    'process.env.REACT_APP_MOTIV_DEMO': JSON.stringify(process.env.REACT_APP_MOTIV_DEMO ?? '1'),
    'process.env.REACT_APP_MOTIV_READ_ONLY': JSON.stringify(process.env.REACT_APP_MOTIV_READ_ONLY ?? '0'),
  },
};

await cp('public', 'build', { recursive: true });
if (serve) {
  const project = await context(options);
  await project.watch();
  const { port } = await project.serve({ servedir: 'build', host: '127.0.0.1', port: 3000 });
  console.log(`http://127.0.0.1:${port}`);
} else {
  await build(options);
}
