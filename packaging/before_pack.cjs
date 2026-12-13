const {Arch}=require('builder-util');
module.exports=context=>require('./release_compliance.cjs').prepare(`${context.electronPlatformName}-${Arch[context.arch]}`);
