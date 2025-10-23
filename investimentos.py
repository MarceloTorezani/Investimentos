import streamlit as st
import plotly.express as px
import pandas as pd
import mysql.connector
from datetime import datetime

try:
    connection = mysql.connector.connect(
        host='srv1938.hstgr.io',  # Or your MySQL server's IP address
        user='u996740910_torezani',
        password='M@rcelo203858',
        database='u996740910_investimento'
    )
    print("Connection successful!")
except mysql.connector.Error as e:
    print(f"Error connecting to MySQL: {e}")

op = pd.read_sql('SELECT * FROM Operacoes', connection)
historico = pd.read_sql('SELECT * FROM historico', connection)
proventos = pd.read_sql('SELECT * FROM Proventos', connection)

op['Data'] = pd.to_datetime(op['Data'])
op['anomes'] = op['Data'].dt.year.astype(str)+op['Data'].dt.month.astype(str).str.zfill(2)

op = op.sort_values(by=['Investidor','Ativo','Data'])
op['ValorOP'] = op['Quantidade']*op['Preco']
op['pm'] = 0

ativos = op.groupby(['Investidor','Ativo',]).agg({'anomes':'min'}).reset_index()

marcacao = pd.DataFrame({'anomes': [], 'Investidor': [], 'Ativo': [], 'Quantidade': [], 'pm': []})
amatual = datetime.today().strftime('%Y%m')
for index, row in ativos.iterrows():
    for index2, row2 in op.loc[(op['Investidor'] == row['Investidor']) & (op['Ativo'] == row['Ativo'])].iterrows():
      if row2['anomes'] == row['anomes']:
        pm = row2['Preco']
        qacum = row2['Quantidade']
        am = row['anomes']
      else:
        while am != row2['anomes']:
          #print(row['Investidor'],row['Ativo'],am,pm)
          new_row_data = {'anomes': am,'Investidor': row['Investidor'], 'Ativo': row['Ativo'], 'Quantidade': qacum, 'pm': pm}
          marcacao.loc[len(marcacao)] = new_row_data
          if str(int(am) + 1)[-2:] == '13':
            am = str(int(am[:4])+1)+'01'
          else:
            am = str(int(am) + 1)
        if row2['Operacao'] !='Venda':
          pm = (pm * qacum + row2['Quantidade'] * row2['Preco'])/(qacum+row2['Quantidade'])
        qacum += row2['Quantidade']
      op.iloc[index2,8] = pm
    while am <= amatual:
      #print(row['Investidor'],row['Ativo'],am,pm)
      new_row_data = {'anomes': am,'Investidor': row['Investidor'], 'Ativo': row['Ativo'], 'Quantidade': qacum, 'pm': pm}
      marcacao.loc[len(marcacao)] = new_row_data
      if str(int(am) + 1)[-2:] == '13':
        am = str(int(am[:4])+1)+'01'
      else:
        am = str(int(am) + 1)


op.loc[op['Operacao']=='Venda','GanhoReal'] = (op['Preco'] - op['pm'])*op['Quantidade']*-1

marcacao = pd.merge(marcacao, historico, on=['anomes','Ativo'], how='left')
marcacao['GanhoAcum'] = marcacao['Quantidade']*(marcacao['Preco']-marcacao['pm'])

proventos['Data_ex'] = pd.to_datetime(proventos['Data_ex'])

proventos = pd.merge(op[['Investidor', 'Ativo', 'Data', 'Quantidade']], proventos, on = 'Ativo')
proventos = proventos.loc[proventos['Data'] < proventos['Data_ex']]
proventos['Proventos'] = proventos['Valor']*proventos['Quantidade']

proventos['anomes'] = proventos['Data_ex'].dt.year.astype(str)+proventos['Data_ex'].dt.month.astype(str).str.zfill(2)
proventos = proventos.groupby(['anomes','Investidor','Ativo']).agg({'Proventos':'sum'}).reset_index()
marcacao = pd.merge(marcacao, proventos, on=['anomes','Investidor','Ativo'], how='left')
marcacao['Proventos'] = marcacao['Proventos'].fillna(0)


#junta o ganho realizado
gr = op.groupby(['Investidor','Ativo','anomes']).agg({'ValorOP': 'sum', 'GanhoReal': 'sum'}).reset_index()
marcacao = pd.merge(marcacao, gr, on = ['Investidor', 'Ativo', 'anomes'], how = 'left')
marcacao['GanhoReal'] = marcacao['GanhoReal'].fillna(0)

Ativo = st.sidebar.selectbox('Ativo', marcacao['Ativo'].unique())

resumo = marcacao.loc[marcacao['Ativo']==Ativo].groupby(['anomes']).agg({'GanhoAcum':'sum', 'Proventos': 'sum', 'GanhoReal': 'sum', 'ValorOP': 'sum'}).reset_index()
resumo = resumo.sort_values(by=['anomes'])
resumo['Ganho'] = resumo['GanhoAcum'] - resumo['GanhoAcum'].shift(1).fillna(0)
resumo['GanhoTotal'] = resumo['Ganho'] + resumo['Proventos'] + resumo['GanhoReal']
ganho = 0
investido = 0
for index, row in resumo.iterrows():
    ganho += row['GanhoTotal']
    investido += row['ValorOP']
    resumo.loc[index,'GanhoTotalAcum'] = ganho
    resumo.loc[index,'InvestidoAcum'] = investido

st.set_page_config(layout="wide")

resumo


col1, col2 = st.columns(2)
col3, col4 = st.columns(2)

graf1 = pd.melt(resumo[['anomes','InvestidoAcum','GanhoTotalAcum']], id_vars=['anomes'], var_name = 'Tipo', value_name='Valor')
fig1 = px.bar(graf1, x = 'anomes', y = 'Valor', color = 'Tipo', title = 'ganho por mês', barmode = 'stack')
fig1.update_layout(barmode='stack',
                  xaxis_type='category')
col1.plotly_chart(fig1)


        



