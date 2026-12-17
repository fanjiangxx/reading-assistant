const manifest=require("../static/answer/manifest.json");
module.exports=new Set(Object.keys(manifest.files).filter(name=>name.endsWith(".js")).map(name=>"/static/answer/"+name));
