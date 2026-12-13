// Copyright (C) 2026 Kapp contributors. GPL-3.0-or-later.
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const {spawnSync} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const readJson = p => JSON.parse(fs.readFileSync(p, 'utf8').replace(/^\uFEFF/, ''));
const sha = data => crypto.createHash('sha256').update(data).digest('hex');
const fileSha = p => sha(fs.readFileSync(p));
const lock = () => readJson(path.join(__dirname, 'release-sources.json'));
const sourceRoots = ['assets', 'docs', 'electron', 'frontend', 'karaoke_app', 'licenses', 'models', 'packaging', 'scripts', 'testAsset', 'vendor'];
const rootFiles = ['.gitattributes', '.gitignore', 'LICENSE', 'LICENSING.md', 'THIRD-PARTY-NOTICES.txt', 'README.md', 'package.json', 'package-lock.json'];
function sourceAllowed(rel) {
  const parts = rel.split('/');
  if (parts.some(p => ['node_modules', 'build', 'dist', 'AGENTS.md', '__pycache__', '.git', '.venv', '.conda-tools'].includes(p))) return false;
  if (/^packaging\/(out|stage|downloads|runtime-build|toolchain)\//.test(rel)) return false;
  if (/^assets\/fonts\//.test(rel) || /^testAsset\/(?!README\.md$)/.test(rel)) return false;
  if (/(?:^|\/)(?:\.env(?:\..*)?|cookies[^/]*|credentials[^/]*|plan\.md)$|(?:roadmap|todo|plan)\.md$/i.test(rel)) return false;
  if (/\.(?:otf|ttf|ttc|woff2?|onnx(?:\.data)?|pth|pt|ckpt|safetensors|mp3|wav|flac|aac|m4a|ogg|opus|mp4|mkv|mov|webm|exe|dll|msi|msix|pdb|obj|o|a|lib|so(?:\.\d+)*|dylib|node|wasm|bin|asar|dmg|pkg|whl|zip|7z|rar|tar|tgz|gz|bz2|xz|zst|blockmap|sha256|py[cod]|log|pem|key|pfx|p12)$/i.test(rel)) return false;
  return true;
}
function walk(dir, prefix = '', boundary = dir) {
  if (!fs.existsSync(dir)) throw new Error(`Missing directory ${dir}`);
  return fs.readdirSync(dir, {withFileTypes:true}).sort((a,b) => a.name.localeCompare(b.name)).flatMap(e => {
    const rel = prefix ? `${prefix}/${e.name}` : e.name;
    if (e.isSymbolicLink()) {
      const target=fs.realpathSync(path.join(dir,e.name));
      const relative=path.relative(boundary,target);
      if(relative==='..' || relative.startsWith('..'+path.sep) || path.isAbsolute(relative)) throw new Error(`Release symlink escapes its component: ${rel}`);
      // PyInstaller macOS frameworks use internal links. Their real directories
      // are visited normally; do not traverse directory aliases or cycles.
      return fs.statSync(target).isDirectory()?[]:[rel];
    }
    return e.isDirectory() ? walk(path.join(dir,e.name),rel,boundary) : [rel];
  });
}
// Filter while walking: never descend into local runtime/download directories.
function sourceFiles() {
  const result = rootFiles.slice();
  function visit(dir, prefix) {
    for (const e of fs.readdirSync(dir,{withFileTypes:true})) {
      const rel = `${prefix}/${e.name}`;
      if (!sourceAllowed(rel + (e.isDirectory() ? '/' : ''))) continue;
      if (e.isSymbolicLink()) throw new Error(`Symlink in source: ${rel}`);
      if (e.isDirectory()) visit(path.join(dir,e.name),rel); else result.push(rel);
    }
  }
  for (const name of sourceRoots) {
    if (name==='testAsset' && !fs.existsSync(path.join(root,name))) continue;
    visit(path.join(root,name),name);
  }
  return result.sort();
}
function run(command,args,options={}) {
  const r=spawnSync(command,args,{encoding:'utf8',maxBuffer:20*1024*1024,...options});
  if(r.error || r.status!==0) throw new Error(`${command} failed: ${r.error || r.stderr || r.stdout}`);
  return r.stdout;
}
async function download(entry) {
  if (!/^[\w.-]+$/.test(entry.file) || !/^[0-9a-f]{64}$/.test(entry.sha256)) throw new Error('Invalid source lock entry');
  const dest=path.join(__dirname,'downloads','sources',entry.file);
  await fsp.mkdir(path.dirname(dest),{recursive:true});
  if(fs.existsSync(dest)) {
    if(fileSha(dest)!==entry.sha256) throw new Error(`Cached source checksum mismatch: ${entry.file}`);
    return dest;
  }
  const response=await fetch(entry.url,{signal:AbortSignal.timeout(180000)});
  if(!response.ok) throw new Error(`Download failed ${response.status}: ${entry.url}`);
  const bytes=Buffer.from(await response.arrayBuffer());
  if(sha(bytes)!==entry.sha256) throw new Error(`Source checksum mismatch: ${entry.file}`);
  await fsp.writeFile(dest,bytes);
  return dest;
}
function assertPlatform(platform) {
  if(!['win32-x64','darwin-arm64'].includes(platform)) throw new Error(`Unsupported release platform: ${platform}`);
}
function componentPaths(platform) {
  return platform==='win32-x64'
    ? {native:'packaging/stage/native/win-x64',ytdlp:'packaging/stage/components/yt-dlp/yt-dlp.exe', installedYtdlp:'components/yt-dlp/yt-dlp.exe',installedNative:'native/win-x64'}
    : {native:'packaging/stage/native/mac-arm64',ytdlp:'packaging/stage/components/yt-dlp-macos/yt-dlp_macos',installedYtdlp:'components/yt-dlp/yt-dlp_macos',installedNative:'native/mac-arm64'};
}
function npmNotices() {
  const seen=new Set(),sections=[];
  function visit(name,from) {
    const pkgFile=require.resolve(`${name}/package.json`,{paths:[from]});
    if(seen.has(pkgFile)) return; seen.add(pkgFile);
    const dir=path.dirname(pkgFile),pkg=readJson(pkgFile);
    const licenseFiles=fs.readdirSync(dir).filter(x=>/^(licen[cs]e|copying|notice)([-._]|$)/i.test(x) && fs.statSync(path.join(dir,x)).isFile());
    if(!licenseFiles.length) throw new Error(`No license text found for runtime dependency ${name}`);
    sections.push(`${pkg.name} ${pkg.version} (${pkg.license || 'see notice'})\n${'-'.repeat(72)}\n`+licenseFiles.map(x=>fs.readFileSync(path.join(dir,x),'utf8')).join('\n'));
    for(const dependency of Object.keys(pkg.dependencies || {})) visit(dependency,dir);
  }
  for(const name of Object.keys(readJson(path.join(root,'package.json')).dependencies)) visit(name,root);
  return sections.join('\n\n')+'\n';
}
async function prepare(platform) {
  assertPlatform(platform);
  const inputs=lock(),pkg=readJson(path.join(root,'package.json')),cp=componentPaths(platform);
  if(pkg.devDependencies.electron!==inputs.electron.version) throw new Error('Electron/source lock mismatch; repin source inputs together');
  const ffCommit=fs.readFileSync(path.join(root,cp.native,'source-commit.txt'),'utf8').trim();
  if(ffCommit!==inputs.ffmpeg.revision) throw new Error('FFmpeg source revision mismatch');
  const configPath=path.join(root,cp.native,'build-configuration.txt');
  const config=fs.readFileSync(configPath,'utf8');
  if(!config.includes('--prefix=/ ') || !config.includes('--disable-gpl') || !config.includes('--disable-nonfree')) {
    throw new Error('Rebuild the pinned FFmpeg tools with the public build script before packaging.');
  }
  if (fileSha(path.join(root,cp.native,'FFMPEG-LICENSE.txt'))!==fileSha(path.join(root,'licenses/FFmpeg-LGPL-2.1.txt'))) {
    throw new Error('Staged FFmpeg license does not match the pinned source.');
  }
  if(fileSha(path.join(root,cp.ytdlp))!==inputs.ytdlp.platforms[platform].executableSha256) throw new Error('yt-dlp binary does not match reviewed source release');
  const model=readJson(path.join(__dirname,'model-manifest.json'));
  for(const m of [model,...model.alternatives]) if(fileSha(path.join(root,'models',m.name))!==m.sha256) throw new Error(`Model checksum mismatch: ${m.name}`);
  const work=path.join(__dirname,'out','compliance',platform);
  const output=path.join(__dirname,'stage','compliance',platform);
  // Delete only these fixed build-owned directories after verifying containment.
  for(const dir of [work,output]) {
    if(!path.resolve(dir).startsWith(__dirname+path.sep)) throw new Error('Unsafe output directory');
    await fsp.rm(dir,{recursive:true,force:true}); await fsp.mkdir(dir,{recursive:true});
  }
  const sourceDir=path.join(work,'source');
  await fsp.mkdir(sourceDir,{recursive:true});
  const files=sourceFiles(), hashes={};
  for(const rel of files) {
    const dest=path.join(sourceDir,'kapp',rel); await fsp.mkdir(path.dirname(dest),{recursive:true});
    await fsp.copyFile(path.join(root,rel),dest); hashes[rel]=fileSha(dest);
  }
  const dependencies=path.join(sourceDir,'dependencies'); await fsp.mkdir(dependencies,{recursive:true});
  for(const entry of inputs.sources) await fsp.copyFile(await download(entry),path.join(dependencies,entry.file));
  const nativeMetadata=path.join(sourceDir,'build-metadata'); await fsp.mkdir(nativeMetadata,{recursive:true});
  for(const name of ['source-commit.txt','build-configuration.txt']) await fsp.copyFile(path.join(root,cp.native,name),path.join(nativeMetadata,name));
  // Preserve the actual Electron distribution's notices, including Chromium.
  const electronDir=path.join(root,'node_modules','electron','dist');
  // Electron 43 installs its runtime on first use, including after a fresh npm ci.
  if (!fs.existsSync(path.join(electronDir,'version'))) require('electron');
  const electronVersion=fs.readFileSync(path.join(electronDir,'version'),'utf8').trim();
  if(electronVersion.replace(/^v/,'')!==inputs.electron.version) throw new Error('Installed Electron version mismatch');
  for(const name of ['LICENSE','LICENSES.chromium.html']) {
    await fsp.copyFile(path.join(electronDir,name),path.join(output,`Electron-${name}`));
    await fsp.copyFile(path.join(electronDir,name),path.join(nativeMetadata,`Electron-${name}`));
  }
  const npmText=npmNotices();
  await fsp.writeFile(path.join(output,'npm-licenses.txt'),npmText);
  await fsp.writeFile(path.join(nativeMetadata,'npm-licenses.txt'),npmText);
  const sourceManifest={schemaVersion:1,product:'Kapp',version:pkg.version,platform,sourceFiles:hashes,dependencies:inputs.sources,ffmpeg:inputs.ffmpeg,electron:inputs.electron,ytdlp:inputs.ytdlp.version};
  await fsp.writeFile(path.join(sourceDir,'SOURCE-MANIFEST.json'),JSON.stringify(sourceManifest,null,2)+'\n');
  await fsp.writeFile(path.join(sourceDir,'README.txt'),
    'Kapp corresponding source\n\nBuild Kapp using kapp/docs/building.md. Dependencies are supplied as original\nsource archives in dependencies/. SOURCE-MANIFEST.json records their origins\nand SHA-256 values. The yt-dlp git archive includes bundle/requirements and\nbuild workflows for its exact release. FFmpeg build scripts are in kapp/packaging;\nactual build settings are in build-metadata/. Electron sources include patches\nand DEPS; the matching Chromium FFmpeg source is supplied separately.\nDo not substitute a different binary without regenerating this source bundle.\n');
  const filename=`Kapp-${pkg.version}-${platform}-sources.tar.gz`;
  await fsp.mkdir(path.join(root,'dist'),{recursive:true});
  const archive=path.join(root,'dist',filename);
  run('tar',['-czf',archive,'-C',sourceDir,'.']);
  const sourceHash=fileSha(archive);
  await fsp.writeFile(archive+'.sha256',`${sourceHash}  ${filename}\n`);
  const installed={};
  for(const rel of walk(path.join(root,cp.native))) installed[`${cp.installedNative}/${rel}`]=fileSha(path.join(root,cp.native,rel));
  installed[cp.installedYtdlp]=fileSha(path.join(root,cp.ytdlp));
  if(platform==='darwin-arm64') {
    const dir=path.dirname(path.join(root,cp.ytdlp));
    for(const rel of walk(dir)) installed[`components/yt-dlp/${rel}`]=fileSha(path.join(dir,rel));
  }
  for(const m of [model,...model.alternatives]) installed[`models/${m.name}`]=m.sha256;
  for(const rel of ['LICENSE','LICENSING.md','THIRD-PARTY-NOTICES.txt','packaging/model-manifest.json',...walk(path.join(root,'licenses')).map(x=>`licenses/${x}`)]) installed[rel]=fileSha(path.join(root,rel));
  for(const rel of walk(output)) installed[`compliance/${rel}`]=fileSha(path.join(output,rel));
  for(const name of ['control.html','control.css','control.js','mobile.html','mobile.css','mobile.js']) installed[`frontend/${name}`]=fileSha(path.join(root,'frontend',name));
  installed['frontend/mpegts.js']=fileSha(path.join(root,'vendor/mpegts/1.8.0/mpegts.js'));
  for(const rel of walk(path.join(root,'karaoke_app')).filter(x=>x.endsWith('.py'))) installed[`backend-app/karaoke_app/${rel}`]=fileSha(path.join(root,'karaoke_app',rel));
  for(const name of ['app-icon.png','placeholder-icon.png','placeholder-note.svg']) installed[`assets/${name}`]=fileSha(path.join(root,'assets',name));
  installed['config/default-config.json']=fileSha(path.join(__dirname,'default-config.json'));
  installed['runtime-locks/runtime-bootstrap.json']=fileSha(path.join(__dirname,'runtime-bootstrap.json'));
  const runtimePlatform=platform==='win32-x64'?'win-64':'osx-arm64';
  for(const suffix of ['conda.lock','pip.lock']) {
    const name=`runtime-${runtimePlatform}.${suffix}`;
    installed[`runtime-locks/${name}`]=fileSha(path.join(__dirname,'locks',name));
  }
  if(platform==='win32-x64') installed['prerequisites/vc_redist.x64.exe']=fileSha(path.join(__dirname,'stage/prerequisites/windows-x64/vc_redist.x64.exe'));
  const manifest={schemaVersion:1,version:pkg.version,platform,sourceArchive:filename,sourceArchiveSha256:sourceHash,installed,sourceFiles:hashes};
  await fsp.writeFile(path.join(output,'release-compliance.json'),JSON.stringify(manifest,null,2)+'\n');
  await fsp.writeFile(path.join(output,'SOURCE-ACCESS.txt'),
    `The corresponding source is ${filename}\nSHA-256: ${sourceHash}\n\nObtain this archive from the same GitHub Release/download location as the Kapp\ninstaller. Distributors must upload it alongside the binary, without extra charge.\nIt contains Kapp, build scripts and matching dependency sources.\nKapp uses FFmpeg under LGPL-2.1-or-later; see licenses/FFmpeg-LGPL-2.1.txt.\nThird-party components retain their own terms; see licenses/ and Electron notices.\n`);
  console.log(`Prepared corresponding source: ${filename}`);
  return manifest;
}
function inspect(resources,platform) {
  assertPlatform(platform);
  const manifest=readJson(path.join(resources,'compliance','release-compliance.json'));
  if(manifest.platform!==platform) throw new Error('Wrong release platform');
  const archive=path.join(root,'dist',manifest.sourceArchive);
  if(fileSha(archive)!==manifest.sourceArchiveSha256) throw new Error('Corresponding source archive is missing or changed');
  for(const [rel,digest] of Object.entries(manifest.installed)) if(fileSha(path.join(resources,rel))!==digest) throw new Error(`Installed resource mismatch: ${rel}`);
  const directions=fs.readFileSync(path.join(resources,'compliance','SOURCE-ACCESS.txt'),'utf8');
  if(!directions.includes(manifest.sourceArchive) || !directions.includes(manifest.sourceArchiveSha256)) throw new Error('Incorrect source access directions');
  // A source edit after preparation invalidates the build.
  for(const [rel,digest] of Object.entries(manifest.sourceFiles)) if(fileSha(path.join(root,rel))!==digest) throw new Error(`Source changed during packaging: ${rel}`);
  const asar=require('@electron/asar'); const app=path.join(resources,'app.asar');
  const extract=rel=>asar.extractFile(app,path.normalize(rel));
  const code=['electron/main.cjs','electron/preload.cjs','electron/mobile_gateway.cjs','electron/runtime_provisioner.cjs'];
  for(const rel of code) if(sha(extract(rel))!==manifest.sourceFiles[rel]) throw new Error(`ASAR source mismatch: ${rel}`);
  // Full texts are shipped both with the dependencies and in resources/licenses.
  for(const name of ['qrcode/license','dijkstrajs/LICENSE.md']) if(!extract(`node_modules/${name}`).length) throw new Error(`Missing ASAR license: ${name}`);
  for(const name of ['qrcode','dijkstrajs']) {
    const expected=readJson(path.join(root,'node_modules',name,'package.json'));
    const actual=JSON.parse(extract(`node_modules/${name}/package.json`).toString());
    if(actual.version!==expected.version) throw new Error(`Packaged dependency version mismatch: ${name}`);
  }
  for(const rel of [...walk(path.join(root,'node_modules/qrcode/lib')).map(x=>`node_modules/qrcode/lib/${x}`),'node_modules/dijkstrajs/dijkstra.js']) {
    if(sha(extract(rel))!==fileSha(path.join(root,rel))) throw new Error(`Packaged dependency code mismatch: ${rel}`);
  }
  const dependencies=new Set();
  const notices=fs.readFileSync(path.join(resources,'compliance/npm-licenses.txt'),'utf8');
  for (const entry of asar.listPackage(app)) {
    const rel=entry.replaceAll('\\','/').replace(/^\//,'');
    if (!/^node_modules\/(?:.*\/)?package\.json$/.test(rel)) continue;
    const pkg=JSON.parse(extract(rel).toString());
    if (!pkg.name || !pkg.version) continue;
    const label=pkg.name+' '+pkg.version;
    if (!notices.includes(label+' (')) throw new Error('Missing npm notice for '+label);
    dependencies.add(label);
  }
  const forbidden=/\.(?:otf|ttf|ttc|woff2?)$/i;
  if(walk(resources).some(p=>forbidden.test(p)) || asar.listPackage(app).some(p=>forbidden.test(p))) throw new Error('Unexpected bundled font file');
  const report={version:manifest.version,platform,sourceArchive:manifest.sourceArchive,sourceArchiveSha256:manifest.sourceArchiveSha256,verifiedResources:Object.keys(manifest.installed).length,asarCodeMatched:true,npmNotices:[...dependencies].sort(),fontFiles:0};
  fs.writeFileSync(path.join(root,'dist',`compliance-inspection-${platform}.json`),JSON.stringify(report,null,2)+'\n');
  console.log(`Verified ${report.verifiedResources} installed resources, ASAR code and licenses; no font files.`);
  return report;
}
function signMac(app) {
  if(process.platform!=='darwin') throw new Error('macOS signing requires macOS');
  const resources=path.join(app,'Contents','Resources');
  // Establish exact source/binary identity before the only permitted transformation:
  // ad-hoc code signing. No resource edits are made inside the app after signing.
  const report=inspect(resources,'darwin-arm64');
  const manifest=readJson(path.join(resources,'compliance/release-compliance.json'));
  const original=new Map(Object.keys(manifest.installed).map(rel=>[rel,fs.readFileSync(path.join(resources,rel))]));
  run('codesign',['--force','--deep','--sign','-',app]);
  run('codesign',['--verify','--deep','--strict','--verbose=2',app]);
  const changed=[];
  for(const [rel,before] of original) {
    const after=fs.readFileSync(path.join(resources,rel));
    if(sha(before)===sha(after)) continue;
    const magic=before.subarray(0,4).toString('hex');
    if(!['cffaedfe','cefaedfe','feedfacf','feedface','cafebabe','bebafeca','cafebabf'].includes(magic)) throw new Error(`Signing changed a non-Mach-O resource: ${rel}`);
    changed.push({path:rel,beforeSha256:sha(before),signedSha256:sha(after)});
  }
  report.adHocSignatureVerified=true; report.signingChanges=changed;
  fs.writeFileSync(path.join(root,'dist','compliance-inspection-darwin-arm64.json'),JSON.stringify(report,null,2)+'\n');
  console.log('Verified the signed macOS bundle; signature changes recorded separately.');
}
module.exports={prepare,inspect,sourceAllowed,sourceFiles,signMac,npmNotices};
if(require.main===module) {
  const [action,platform,resources]=process.argv.slice(2);
  Promise.resolve(action==='prepare'?prepare(platform):action==='inspect'?inspect(path.resolve(resources),platform):action==='sign-macos'?signMac(path.resolve(resources)):Promise.reject(new Error('Use prepare PLATFORM, inspect PLATFORM RESOURCES or sign-macos darwin-arm64 APP'))).catch(e=>{console.error(e);process.exitCode=1;});
}
