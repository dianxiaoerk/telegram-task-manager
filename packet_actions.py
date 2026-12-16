"""Bounded durable packet action-intent keys; no message text or callback data."""
import math
import time
from storage import read_json,write_json


class PacketActions:
    def __init__(self,path=None,*,clock=time.time,ttl=86400,maximum=5000):
        self.path,self.clock,self.ttl,self.maximum=path,clock,ttl,maximum
        self.entries={}
        raw=read_json(path,{'version':1,'entries':[]}) if path is not None else {'version':1,'entries':[]}
        if not isinstance(raw,dict) or raw.get('version')!=1 or not isinstance(raw.get('entries'),list):
            raise ValueError('红包动作去重记录无效，未继续领取')
        if len(raw['entries'])>maximum:raise ValueError('红包动作去重记录超过容量，未继续领取')
        for row in raw['entries']:
            if not isinstance(row,list) or len(row)!=4:raise ValueError('红包动作去重记录格式无效')
            account,chat,message,stamp=row
            self.validate_key((account,chat,message))
            if type(stamp) not in (int,float) or not math.isfinite(stamp):raise ValueError('红包动作去重时间无效')
            if stamp+self.ttl>self.clock():self.entries[(account,chat,message)]=stamp

    @staticmethod
    def validate_key(key):
        if (not isinstance(key,tuple) or len(key)!=3 or not isinstance(key[0],str) or not key[0] or len(key[0])>200
                or type(key[1]) is not int or type(key[2]) is not int or key[2]<=0):
            raise ValueError('红包动作标识无效，未提交')

    def contains(self,key):
        stamp=self.entries.get(key)
        return stamp is not None and stamp+self.ttl>self.clock()

    def record(self,key):
        self.validate_key(key)
        now=self.clock()
        if self.contains(key):return False
        entries={k:v for k,v in self.entries.items() if v+self.ttl>now}
        if len(entries)>=self.maximum:raise ValueError('红包动作去重记录已满，未提交，请检查记录')
        entries[key]=now
        if self.path is not None:
            write_json(self.path,{'version':1,'entries':[[*k,v] for k,v in entries.items()]})
        self.entries=entries
        return True
