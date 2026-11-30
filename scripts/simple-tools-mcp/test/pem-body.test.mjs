import test from 'node:test';
import assert from 'node:assert/strict';
import {scanSecret} from '../src/contract.js';
test('PEM body required, partial body still refused',()=>{
 for(const kind of ['', 'RSA ', 'EC ', 'OPENSSH ', 'ENCRYPTED ']){
  const h='-----BEGIN '+kind+'PRIVATE KEY-----';
  for(const text of [h,h+'\n',h+'\n-----END '+kind+'PRIVATE KEY-----',h+'\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0000\n'])assert.equal(scanSecret(text),null);
  for(const decoration of ['> ', '| ', '* ', '# ', '&#10;', '    > '])assert.equal(scanSecret(h+'\n'+decoration+'QUJD'),'private key block');
  for(const tail of ['\nA',String.raw`\nQUJD`,"' + 'QUJD",'\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0000\nQUJD'])assert.equal(scanSecret(h+tail),'private key block');
 }
});
