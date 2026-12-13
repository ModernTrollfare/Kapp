const path=require('node:path');
const {Arch}=require('builder-util');
module.exports=context=>{
  const platform=`${context.electronPlatformName}-${Arch[context.arch]}`;
  const resources=context.electronPlatformName==='darwin'
    ? path.join(context.appOutDir,`${context.packager.appInfo.productFilename}.app`,'Contents','Resources')
    : path.join(context.appOutDir,'resources');
  require('./release_compliance.cjs').inspect(resources,platform);
};
