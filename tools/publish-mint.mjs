#!/usr/bin/env node
// No wallet access, chain writes or automatic service activation. Run after real finalized initialization.
import {readFileSync,writeFileSync,renameSync} from "node:fs";
import {execFileSync} from "node:child_process";
import {validateRelease,readState,verifyBinary,rpc,GENESIS,HASH,PROGRAM_BYTES} from "../assets/core.mjs";
const args=process.argv.slice(2),push=args.includes("--publish"),file=args.find(x=>!x.startsWith("--"));if(!file)throw Error("Usage: node tools/publish-mint.mjs identity.json [--publish]");
const identity=JSON.parse(readFileSync(file,"utf8"));const i={mint:identity.mint,program:identity.program,config:identity.config,upgradeAuthority:identity.upgradeAuthority,creationSignature:identity.creationSignature,programSha256:HASH,programBytes:PROGRAM_BYTES};
const r=validateRelease({schema:1,network:"solana-mainnet",stage:"identity-published",identity:i,market:null,services:{deposit:false,redeem:false,trading:false,jupiter:false},custody:"V1 threshold custody",note:"Finalized mainnet identity; service activation remains separate."});
const old=validateRelease(JSON.parse(readFileSync("release.json","utf8")));if(old.identity!==null)throw Error("Official identity already published; refusing overwrite");
const s=await readState(i);await verifyBinary(i,s);if(s.supply!==0n||s.recorded!==0n||s.pending!==0n||s.mode!==0)throw Error("Initial identity must have zero supply and paused controller");
const tx=await rpc("getTransaction",[i.creationSignature,{commitment:"finalized",encoding:"jsonParsed",maxSupportedTransactionVersion:0}]);const instructions=[...(tx?.transaction?.message?.instructions??[]),...(tx?.meta?.innerInstructions??[]).flatMap(x=>x.instructions??[])];if(!tx||tx.meta?.err!==null||!instructions.some(x=>x.programId==="TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"&&["initializeMint","initializeMint2"].includes(x.parsed?.type)&&x.parsed?.info?.mint===i.mint&&x.parsed.info.decimals===0))throw Error("Finalized successful SPL mint initialization not found");
const git=(...x)=>execFileSync("git",x,{encoding:"utf8",stdio:["ignore","pipe","inherit"]}).trim();
if(push){if(git("branch","--show-current")!=="main"||!["https://github.com/BET-Protocol/Bitcoin-Enforced-Token.git","git@github.com:BET-Protocol/Bitcoin-Enforced-Token.git"].includes(git("remote","get-url","origin"))||git("status","--porcelain","--untracked-files=no"))throw Error("Use a clean main checkout of official repository");git("fetch","origin","main");if(git("rev-parse","HEAD")!==git("rev-parse","origin/main"))throw Error("Synchronize with official main first")}
writeFileSync("release.json.tmp",JSON.stringify(r,null,2)+"\n",{flag:"wx"});renameSync("release.json.tmp","release.json");
if(push){git("add","--","release.json");git("commit","-m","Publish verified finalized BET mainnet identity","--","release.json");git("push","origin","HEAD:main")}
console.log(JSON.stringify({mint:i.mint,finalizedSlot:s.slot,published:push,servicesEnabled:false}));
