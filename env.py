import logs
from environs import Env
from loguru import logger

logger.info(logs.LOG_FILE)
logger.info("Loading environment variables...")
  

env = Env()
env.read_env()


  
 


A = env.str("A")
logger.info(f"A: {A}")
B = env.str("B")
logger.info(f"B: {B}")
C = env.str("C")
logger.info(f"C: {C}")


