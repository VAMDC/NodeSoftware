
# define a simple SQL grammar
from pyparsing import *

def setupSQLparser():
    selectStmt = Forward()
    selectToken = Keyword("select", caseless=True)
    ident = Word( alphas, alphanums+'.' ).setName("identifier")
    columnName     = delimitedList( ident, ",", )#combine=True )
    columnNameList = Group( delimitedList( columnName ) )
    fromToken   = Keyword("from", caseless=True)
    tableName      = delimitedList( ident, ".", combine=True )
    tableNameList  = Group( delimitedList( tableName ) )
    whereExpression = Forward()
    and_ = Keyword("and", caseless=True)
    or_ = Keyword("or", caseless=True)
    in_ = Keyword("in", caseless=True)
    not_ = Keyword("not", caseless=True)
    E = CaselessLiteral("E")
    binop = oneOf("= != < > >= <= <> like", caseless=True)
    arithSign = Word("+-",exact=1)
    realNum = Combine( Optional(arithSign) + ( Word( nums ) + "." + Optional( Word(nums) )  |
                                           ( "." + Word(nums) ) ) +
                       Optional( E + Optional(arithSign) + Word(nums) ) )
    intNum = Combine( Optional(arithSign) + Word( nums ) +
                      Optional( E + Optional(arithSign) + Word(nums) ) )

    columnRval = realNum | intNum | quotedString
    whereCondition = Optional(not_) + Group(
        ( columnName + binop + columnRval ) |
        ( columnName + in_ + "(" + delimitedList( columnRval ) + ")" ) |
        ( "(" + whereExpression + ")" )
        )
    whereExpression << whereCondition + ZeroOrMore( ( and_ | or_ ) + whereExpression )

    selectStmt      << ( selectToken +
                         Optional(CaselessLiteral('count')).setResultsName("count")  +
                         Optional(Group(CaselessLiteral('top') + intNum )).setResultsName("top") +
                         ( oneOf('* ALL', caseless=True) | columnNameList ).setResultsName( "columns" ) +
                         Optional(Group(fromToken + tableNameList)).setResultsName( "from" ) +
                         Optional( CaselessLiteral("where") + whereExpression.setResultsName("where") ) +
                         Optional(ZeroOrMore(CaselessLiteral(";")|CaselessLiteral(" ")))
                         )

    # define Oracle comment format, and ignore them
    oracleSqlComment = "--" + restOfLine
    selectStmt.ignore( oracleSqlComment )

    return selectStmt

SQL=setupSQLparser()

############ SQL PARSER FINISHED; SOME HELPER THINGS BELOW

from django.db.models import Q, F
from django.conf import settings
from importlib import import_module
DICTS = import_module(settings.NODEPKG+'.dictionaries')
from requests.utils import CaseInsensitiveDict as CaselessDict
RESTRICTABLES=CaselessDict(DICTS.RESTRICTABLES)

from django.db.models.query_utils import Q as QType
import logging
log = logging.getLogger('vamdc.tap.sql')

# Q-objects for always True / False
QTrue = Q(pk=F('pk'))
QFalse = ~QTrue

OPTRANS= { # transfer SQL operators to django-style
    '<':  '__lt',
    '>':  '__gt',
    '=':  '__exact',
    '<=': '__lte',
    '>=': '__gte',
    '!=': '',
    '<>': '',
    'in': '__in',
    'like': '',
}

def splitWhere(ws, counter=0):
    logic = []
    rests = {}
    for w in ws:
        if type(w) == str: logic.append(w)
        # a nested group is a ParseResults, unhashable where ParseResults
        # defines __eq__ (pyparsing commit a6ae98ba, in the 3.3.4 git tag
        # and in master, not in the 3.3.4 wheel on PyPI): only a str can be
        # an operator
        elif isinstance(w[1], str) and w[1] in OPTRANS:
            logic.append('r%s'%counter)
            rests[str(counter)] = w.asList()
            counter += 1
        else:
            l,r, counter=splitWhere(w, counter)
            logic += l
            rests = dict(rests, **r)

    return logic,rests,counter

def applyRestrictFu(rs,restrictables=RESTRICTABLES):
    r, op, foo = rs[0], rs[1], rs[2:]
    if r not in restrictables: return rs
    if callable(restrictables[r]):
        return restrictables[r](*rs) # this runs the function!

    if not isinstance(restrictables[r], tuple): return rs
    if len(foo) != 1:
        log.debug('Applying a function to a Restrictable works only on a single value')
        return rs
    try:
        bla, fu = restrictables[r]
        rs = [r] + fu(op,foo[0])
    except Exception as e:
        log.debug('Could not apply function %s to Restrictable %s. Therefore interpreting the tuple as two search possibilities.'%(fu,r))

    return rs

LOGICTRANS = {'and': '&', 'or': '|', 'not': '~', '(': '(', ')': ')'}

def mergeQwithLogic(qdict, logic):
    env = {f"r{r}": q for r, q in qdict.items()}
    # only these tokens may reach eval(), whatever the grammar lets through
    expr = []
    for token in logic:
        if token in env: expr.append(token)
        elif token.lower() in LOGICTRANS: expr.append(LOGICTRANS[token.lower()])
        else: raise ValueError('Invalid token in query logic: %r' % token)

    try:
        return eval(' '.join(expr), {'__builtins__': {}}, env)
    except Exception as e:
        raise ValueError('Could not combine the restrictions of the query') from e



def checkLen1(x):
    if type(x) != list:
        log.error('this should have been a list: %s'%x)
    elif len(x) != 1:
        log.error('this should only have ha one element: %s'%x)
    else:
        return x[0].strip('\'"')


def restriction2Q(rs, restrictables=RESTRICTABLES):
    if isinstance(rs,QType): # we are done because it is already a Q-object
        return rs

    r, op, foo = rs[0], rs[1], rs[2:]
    if r not in restrictables:
        log.debug('Restrictable "%s" not supported!'%r)
        raise Exception('Restrictable "%s" not supported!'%r)

    if type(restrictables[r]) == tuple:
        rest_rhs = restrictables[r][0]
    else: rest_rhs = restrictables[r]

    if op=='in':
        if not (foo[0]=='(' and foo[-1]==')'):
            log.error('Values for IN not bracketed: %s'%foo)
        else: foo=foo[1:-1]
        ins = [i.strip('\'"') for i in foo]
        return Q(**{rest_rhs+'__in':ins})
    if op=='like':
        foo=checkLen1(foo)
        if foo.startswith('%') and foo.endswith('%'): o='__contains'
        elif foo.startswith('%'): o='__endswith'
        elif foo.endswith('%'): o='__startswith'
        else:
            o='__exact'
            log.warning('LIKE operator used without percent signs. Treating as __exact. (Underscore and [] are unsupported)')
        return Q(**{rest_rhs+o:foo.strip('%')})
    if op=='<>' or op=='!=':
        foo = checkLen1(foo)
        if foo.lower() == 'null':
            return Q(**{rest_rhs+'__isnull':False})
        else:
            return ~Q(**{rest_rhs: foo})

    foo = checkLen1(foo)
    return Q(**{rest_rhs+OPTRANS[op]: foo})

def sql2Q(sql):
    log.debug('Starting sql2Q.')
    if not sql.where:
        return Q()
    logic,rs,count = splitWhere(sql.where)
    log.debug('splitWhere() returned: logic: %s\nrs: %s\ncount: %s'%(logic,rs,count))
    qdict = {}
    for i,r in rs.items(): # loop over restrictions
        r = applyRestrictFu(r)
        log.debug('after applyRestrictFu(): %s'%r)
        q = restriction2Q(r)
        log.debug('after restriction2Q(rs): %s'%q)
        qdict[i] = q

    return mergeQwithLogic(qdict,logic)


# where2q() built a string of Python code with the query values pasted in,
# for the node to eval(): remote code execution. The name stays importable so
# that nodes which still call it fail with an explanation.
def where2q(ws, restrictables=None):
    raise NotImplementedError('where2q() has been removed because eval() of its result '
                              'executes code from the query. Use q = sql2Q(sql) instead.')
